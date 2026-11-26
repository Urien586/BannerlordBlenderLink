using System;
using System.Collections.Concurrent;
using System.Collections.Generic;
using System.Linq;
using System.Net;
using System.Net.Sockets;
using System.Text;
using System.Text.RegularExpressions;
using System.Threading;
using TaleWorlds.Engine;
using TaleWorlds.Library;
using TaleWorlds.MountAndBlade;

namespace BlenderLink;

// Editor-only live link: Blender writes FBX/textures into AssetSources, then sends one line
// ("RELOAD name1 name2" or "PING") to 127.0.0.1:Port. On the main thread we ask the engine to
// reimport changed sources and then swap the meta meshes of matching entities in the open scene.
public class SubModule : MBSubModuleBase
{
	public const int Port = 52740;

	// shortcut: fixed wait between reimport and mesh swap, not a real "import finished" signal; upgrade if big FBX files swap too early.
	private const float SwapDelaySeconds = 1.5f;
	private const int MaxLineBytes = 16 * 1024;
	private const int ClientTimeoutMs = 3000;

	private static readonly Regex NameRx = new Regex("^[A-Za-z0-9_.\\-]{1,128}$");

	private readonly ConcurrentQueue<string[]> _jobs = new ConcurrentQueue<string[]>();
	// Engine calls (including Debug.Print) must stay on the main thread; background threads queue log lines here.
	private static readonly ConcurrentQueue<string> _logs = new ConcurrentQueue<string>();
	private volatile bool _hasScene;
	private TcpListener _listener;
	private Thread _thread;
	private string[] _pending;
	private float _wait;

	private static bool IsEditorBuild => AppDomain.CurrentDomain.BaseDirectory.IndexOf("Win64_Shipping_wEditor", StringComparison.OrdinalIgnoreCase) >= 0;

	protected override void OnSubModuleLoad()
	{
		base.OnSubModuleLoad();
		if (!IsEditorBuild)
			return;
		try
		{
			_listener = new TcpListener(IPAddress.Loopback, Port);
			_listener.Start();
			_thread = new Thread(Listen) { IsBackground = true, Name = "BlenderLink" };
			_thread.Start();
			Log("listening on 127.0.0.1:" + Port);
		}
		catch (Exception ex)
		{
			Log("could not start: " + ex.Message);
		}
	}

	protected override void OnSubModuleUnloaded()
	{
		var listener = _listener;
		_listener = null; // first, so Listen() sees the stop instead of logging an accept failure
		try { listener?.Stop(); } catch { }
		base.OnSubModuleUnloaded();
	}

	protected override void OnApplicationTick(float dt)
	{
		base.OnApplicationTick(dt);
		while (_logs.TryDequeue(out var line))
			Debug.Print(line, 0, Debug.DebugColor.Cyan, 17592186044416uL);
		try { _hasScene = MBEditor._editorScene != null; } catch { _hasScene = false; }

		if (_pending == null && !_jobs.IsEmpty)
		{
			// Coalesce everything queued so far: N quick saves cost one reimport, not N.
			var names = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
			while (_jobs.TryDequeue(out var job))
				names.UnionWith(job);
			_pending = names.ToArray();
			_wait = SwapDelaySeconds;
			try
			{
				Utilities.CheckResourceModifications();
				Log("reimport requested for: " + string.Join(", ", _pending));
			}
			catch (Exception ex)
			{
				Log("CheckResourceModifications failed for " + string.Join(", ", _pending) + ": " + ex.Message);
			}
			return;
		}
		if (_pending != null && (_wait -= dt) <= 0f)
		{
			var names = _pending;
			_pending = null;
			try
			{
				Log("refreshed " + SwapMeshes(names) + " mesh component(s) for: " + string.Join(", ", names));
			}
			catch (Exception ex)
			{
				Log("refresh failed for " + string.Join(", ", names) + ": " + ex.Message);
			}
		}
	}

	// Replace every meta mesh component whose name is in `names` with a fresh copy from the resource system,
	// keeping the per-instance settings a scene stores on the component (frame, factor colours, arguments, mask).
	private static int SwapMeshes(string[] names)
	{
		Scene scene = MBEditor._editorScene;
		if (scene == null || names.Length == 0)
			return 0;
		var wanted = new HashSet<string>(names, StringComparer.OrdinalIgnoreCase);
		var entities = new List<GameEntity>();
		scene.GetEntities(ref entities); // includes child entities (checked in tests/InGame)
		int count = 0;
		foreach (GameEntity entity in entities)
		{
			for (int i = entity.MultiMeshComponentCount - 1; i >= 0; i--)
			{
				MetaMesh old = entity.GetMetaMesh(i);
				string name = old?.GetName();
				if (name == null || !wanted.Contains(name))
					continue;
				MetaMesh fresh = MetaMesh.GetCopy(name, showErrors: false, mayReturnNull: true);
				if (fresh == null)
					continue;
				fresh.Frame = old.Frame;
				// v1.5.7 (measured in tests/InGame): SetFactor2 writes factor 1, so factor 2 only goes in through
				// SetFactor2Linear, which applies ~gamma 1/2.2; feed it the inverse. Default (white) stays untouched.
				uint f1 = old.GetFactor1(), f2 = old.GetFactor2();
				if (f1 != fresh.GetFactor1())
					fresh.SetFactor1(f1);
				if (f2 != fresh.GetFactor2())
					fresh.SetFactor2Linear(ToLinear(f2));
				Vec3 arg2 = old.GetVectorArgument2();
				fresh.SetVectorArgument2(arg2.x, arg2.y, arg2.z, arg2.w);
				fresh.VectorUserData = old.VectorUserData;
				fresh.SetVisibilityMask(old.GetVisibilityMask());
				// shortcut: the first vector argument has no getter in the managed API, so it resets to the resource default.
				entity.RemoveMultiMesh(old);
				entity.AddMultiMesh(fresh);
				count++;
			}
		}
		return count;
	}

	// ARGB colour as GetFactor2 returns it -> the linear value SetFactor2Linear expects (alpha unchanged).
	internal static uint ToLinear(uint argb)
	{
		uint ch(int shift) => (uint)Math.Round(255.0 * Math.Pow(((argb >> shift) & 0xFF) / 255.0, 2.2)) << shift;
		return (argb & 0xFF000000u) | ch(16) | ch(8) | ch(0);
	}

	private void Listen()
	{
		while (true)
		{
			TcpClient client;
			try
			{
				client = _listener.AcceptTcpClient();
			}
			catch (Exception ex)
			{
				if (_listener == null)
					return; // stopped by OnSubModuleUnloaded
				Log("accept failed: " + ex.Message);
				Thread.Sleep(200);
				continue;
			}
			// One thread-pool item per client, so a silent or slow client cannot block the next one.
			ThreadPool.QueueUserWorkItem(_ => Serve(client));
		}
	}

	private void Serve(TcpClient client)
	{
		try
		{
			using (client)
			{
				client.ReceiveTimeout = ClientTimeoutMs;
				client.SendTimeout = ClientTimeoutMs;
				var stream = client.GetStream();
				string reply = Handle(ReadLine(stream, Environment.TickCount + ClientTimeoutMs));
				byte[] bytes = Encoding.UTF8.GetBytes(reply + "\n");
				stream.Write(bytes, 0, bytes.Length);
			}
		}
		catch (Exception ex)
		{
			Log("client error: " + ex.Message);
		}
	}

	// Reads one '\n'-terminated UTF-8 line with an overall deadline and size cap; null on EOF/timeout/oversize.
	private static string ReadLine(NetworkStream stream, int deadline)
	{
		var buf = new List<byte>(256);
		while (buf.Count < MaxLineBytes && Environment.TickCount - deadline < 0)
		{
			int b = stream.ReadByte();
			if (b < 0)
				break;
			if (b == '\n')
				return Encoding.UTF8.GetString(buf.ToArray()).TrimEnd('\r');
			buf.Add((byte)b);
		}
		return buf.Count > 0 && buf.Count < MaxLineBytes && Environment.TickCount - deadline < 0 ? Encoding.UTF8.GetString(buf.ToArray()) : null;
	}

	internal string Handle(string line)
	{
		try
		{
			string[] parts = (line ?? "").Split(new[] { ' ' }, StringSplitOptions.RemoveEmptyEntries);
			if (parts.Length == 0)
				return "ERR empty";
			switch (parts[0].ToUpperInvariant())
			{
				case "PING":
					return "PONG " + (_hasScene ? "scene" : "noscene");
				case "RELOAD":
					string[] names = parts.Skip(1).ToArray();
					if (names.Length == 0 || names.Length > 256)
						return "ERR need 1-256 names";
					if (names.Any(n => !NameRx.IsMatch(n)))
						return "ERR bad name";
					_jobs.Enqueue(names);
					return "OK queued " + names.Length;
				default:
					return "ERR unknown command";
			}
		}
		catch (Exception ex)
		{
			return "ERR internal " + ex.Message;
		}
	}

	private static void Log(string msg) => _logs.Enqueue("[BlenderLink] " + msg);
}
