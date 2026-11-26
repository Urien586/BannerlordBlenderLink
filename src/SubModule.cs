using System;
using System.Collections.Concurrent;
using System.Collections.Generic;
using System.IO;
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

	private static readonly Regex NameRx = new Regex("^[A-Za-z0-9_.\\-]{1,128}$");

	private readonly ConcurrentQueue<string[]> _jobs = new ConcurrentQueue<string[]>();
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
		try { _listener?.Stop(); } catch { }
		base.OnSubModuleUnloaded();
	}

	protected override void OnApplicationTick(float dt)
	{
		base.OnApplicationTick(dt);
		if (_pending == null && _jobs.TryDequeue(out var names))
		{
			try
			{
				Utilities.CheckResourceModifications();
				Log("reimport requested for: " + string.Join(", ", names));
			}
			catch (Exception ex)
			{
				Log("CheckResourceModifications failed: " + ex.Message);
			}
			_pending = names;
			_wait = SwapDelaySeconds;
			return;
		}
		if (_pending != null && (_wait -= dt) <= 0f)
		{
			var names2 = _pending;
			_pending = null;
			try
			{
				Log("refreshed " + SwapMeshes(names2) + " mesh component(s)");
			}
			catch (Exception ex)
			{
				Log("refresh failed: " + ex.Message);
			}
		}
	}

	// Replace every meta mesh component whose name is in `names` with a fresh copy from the resource system.
	private static int SwapMeshes(string[] names)
	{
		Scene scene = MBEditor._editorScene;
		if (scene == null || names.Length == 0)
			return 0;
		var wanted = new HashSet<string>(names, StringComparer.OrdinalIgnoreCase);
		var entities = new List<GameEntity>();
		scene.GetEntities(ref entities);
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
				entity.RemoveMultiMesh(old);
				entity.AddMultiMesh(fresh);
				count++;
			}
		}
		return count;
	}

	private void Listen()
	{
		while (true)
		{
			TcpClient client;
			try { client = _listener.AcceptTcpClient(); }
			catch { return; } // listener stopped
			try
			{
				using (client)
				{
					client.ReceiveTimeout = 2000;
					var stream = client.GetStream();
					var reader = new StreamReader(stream, Encoding.UTF8);
					var writer = new StreamWriter(stream, new UTF8Encoding(false)) { AutoFlush = true };
					writer.WriteLine(Handle(reader.ReadLine()));
				}
			}
			catch (Exception ex)
			{
				Log("client error: " + ex.Message);
			}
		}
	}

	internal string Handle(string line)
	{
		string[] parts = (line ?? "").Split(new[] { ' ' }, StringSplitOptions.RemoveEmptyEntries);
		if (parts.Length == 0)
			return "ERR empty";
		switch (parts[0].ToUpperInvariant())
		{
			case "PING":
				return "PONG " + (MBEditor._editorScene != null ? "scene" : "noscene");
			case "RELOAD":
				string[] names = parts.Skip(1).Take(256).ToArray();
				if (names.Any(n => !NameRx.IsMatch(n)))
					return "ERR bad name";
				_jobs.Enqueue(names);
				return "OK queued " + names.Length;
			default:
				return "ERR unknown command";
		}
	}

	private static void Log(string msg)
	{
		Debug.Print("[BlenderLink] " + msg, 0, Debug.DebugColor.Cyan, 17592186044416uL);
	}
}
