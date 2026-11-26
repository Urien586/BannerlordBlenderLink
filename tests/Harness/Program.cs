using System;
using System.Collections.Concurrent;
using Stopwatch = System.Diagnostics.Stopwatch;
using System.IO;
using System.Linq;
using System.Net;
using System.Net.Sockets;
using System.Reflection;
using System.Text;
using System.Threading;
using TaleWorlds.Library;

// Usage:
//   Harness selftest                            run all checks in-process, exit code = number of failures
//   Harness serve <secs> [stopAfterProcessed]   run the module + fake tick loop for external clients (Blender)
//   Harness gate                                only check the port stays closed (run from a folder WITHOUT Win64_Shipping_wEditor)
static class Program
{
	const int Port = 52740;
	static readonly ConcurrentQueue<string> Logs = new ConcurrentQueue<string>();
	static readonly Stopwatch Clock = Stopwatch.StartNew();
	static volatile bool _stopTicks, _hold;
	static int _ticks, _tickThrows;
	static int _fails;
	static BlenderLink.SubModule _sub;
	static MethodInfo _load, _tick, _unload;

	// Captures Debug.Print so the module's [BlenderLink] lines are visible (Debug.Print is a no-op without a manager).
	class Dbg : IDebugManager
	{
		void Add(string s) { var l = "[" + Clock.ElapsedMilliseconds.ToString("D6") + "ms] " + s; Logs.Enqueue(l); Console.WriteLine(l); }
		public void Print(string message, int logLevel = 0, Debug.DebugColor color = Debug.DebugColor.White, ulong debugFilter = 17592186044416uL) => Add(message);
		public void PrintError(string error, string stackTrace, ulong debugFilter = 17592186044416uL) => Add("ERROR " + error);
		public void PrintWarning(string warning, ulong debugFilter = 17592186044416uL) => Add("WARN " + warning);
		public void ShowError(string message) => Add("ShowError " + message);
		public void ShowWarning(string message) { }
		public void Assert(bool condition, string message, string callerFile = "", string callerMethod = "", int callerLine = 0) { }
		public void SilentAssert(bool condition, string message = "", bool getDump = false, string callerFile = "", string callerMethod = "", int callerLine = 0) { }
		public void ShowMessageBox(string lpText, string lpCaption, uint uType) { }
		public void DisplayDebugMessage(string message) { }
		public void WatchVariable(string name, object value) { }
		public void WriteDebugLineOnScreen(string message) { }
		public void RenderDebugLine(Vec3 position, Vec3 direction, uint color = uint.MaxValue, bool depthCheck = false, float time = 0f) { }
		public void RenderDebugSphere(Vec3 position, float radius, uint color = uint.MaxValue, bool depthCheck = false, float time = 0f) { }
		public void RenderDebugText3D(Vec3 position, string text, uint color = uint.MaxValue, int screenPosOffsetX = 0, int screenPosOffsetY = 0, float time = 0f) { }
		public void RenderDebugFrame(MatrixFrame frame, float lineLength, float time = 0f) { }
		public void RenderDebugText(float screenX, float screenY, string text, uint color = uint.MaxValue, float time = 0f) { }
		public void RenderDebugRectWithColor(float left, float bottom, float right, float top, uint color = uint.MaxValue) { }
		public Vec3 GetDebugVector() => default;
		public void SetDebugVector(Vec3 value) { }
		public void SetCrashReportCustomString(string customString) { }
		public void SetCrashReportCustomStack(string customStack) { }
		public void SetTestModeEnabled(bool testModeEnabled) { }
		public void AbortGame() { }
		public void DoDelayedexit(int returnCode) { }
		public void ReportMemoryBookmark(string message) { }
	}

	static int Main(string[] args)
	{
		Console.OutputEncoding = new UTF8Encoding(false);
		Debug.DebugManager = new Dbg();
		Console.WriteLine("BaseDirectory = " + AppDomain.CurrentDomain.BaseDirectory);
		string mode = args.Length > 0 ? args[0] : "selftest";
		_sub = new BlenderLink.SubModule();
		var flags = BindingFlags.Instance | BindingFlags.NonPublic | BindingFlags.Public;
		var t = typeof(BlenderLink.SubModule);
		_load = t.GetMethod("OnSubModuleLoad", flags);
		_tick = t.GetMethod("OnApplicationTick", flags);
		_unload = t.GetMethod("OnSubModuleUnloaded", flags);
		_load.Invoke(_sub, null);
		if (mode == "gate")
		{
			Thread.Sleep(500);
			bool open = PortOpen();
			Check("gate: port " + Port + " closed when BaseDirectory has no Win64_Shipping_wEditor", !open, "port open = " + open);
			return _fails;
		}
		new Thread(TickLoop) { IsBackground = true, Name = "FakeMain" }.Start();
		if (mode == "serve")
		{
			int secs = args.Length > 1 ? int.Parse(args[1]) : 60;
			int stopAfter = args.Length > 2 ? int.Parse(args[2]) : 0;
			Console.WriteLine("SERVING " + secs + "s, stopAfterProcessed=" + stopAfter);
			var end = Clock.ElapsedMilliseconds + secs * 1000L;
			// Hold ticks until the expected jobs are in the module's queue, so we can read the names the listener received.
			var jobs = (ConcurrentQueue<string[]>)typeof(BlenderLink.SubModule).GetField("_jobs", BindingFlags.Instance | BindingFlags.NonPublic).GetValue(_sub);
			int seen = 0;
			_hold = stopAfter > 0;
			while (Clock.ElapsedMilliseconds < end && (stopAfter == 0 || Processed() < stopAfter))
			{
				var all = jobs.ToArray();
				for (; seen < all.Length; seen++) Console.WriteLine("RECEIVED_JOB [" + string.Join(" ", all[seen]) + "] (" + all[seen].Length + " names)");
				if (_hold && seen >= stopAfter) { Console.WriteLine("RELEASING ticks"); _hold = false; }
				Thread.Sleep(5);
			}
			Thread.Sleep(300);
			_stopTicks = true;
			_unload.Invoke(_sub, null);
			Console.WriteLine("SERVE DONE ticks=" + _ticks + " tickThrows=" + _tickThrows);
			return 0;
		}
		SelfTest();
		return _fails;
	}

	static int Requested() => CountLogs("reimport requested") + CountLogs("CheckResourceModifications failed");

	static int Processed() => CountLogs("refreshed ") + CountLogs("refresh failed");

	static void TickLoop()
	{
		var sw = Stopwatch.StartNew(); long last = 0;
		while (!_stopTicks)
		{
			if (_hold) { Thread.Sleep(2); last = sw.ElapsedMilliseconds; continue; }
			long now = sw.ElapsedMilliseconds; float dt = (now - last) / 1000f; last = now;
			try { _tick.Invoke(_sub, new object[] { dt }); }
			catch (Exception ex) { Interlocked.Increment(ref _tickThrows); Console.WriteLine("TICK THREW " + (ex.InnerException ?? ex)); }
			Interlocked.Increment(ref _ticks);
			Thread.Sleep(16);
		}
	}

	static void Check(string name, bool ok, string detail, bool xfail = false)
	{
		if (!ok && !xfail) _fails++;
		Console.WriteLine((ok ? "PASS " : xfail ? "XFAIL " : "FAIL ") + name + " :: " + detail);
	}

	static int CountLogs(string needle) => Logs.Count(l => l.Contains(needle));

	static bool PortOpen()
	{
		try { using (var c = new TcpClient()) { c.Connect(IPAddress.Loopback, Port); return true; } }
		catch (SocketException) { return false; }
	}

	// Sends payload (adds \n unless newline=false, then half-closes), returns first reply line,
	// "<EOF>" if the server closed without replying, "<TIMEOUT>" if nothing came in time.
	static string Ask(string payload, bool newline = true, int timeoutMs = 6000)
	{
		try
		{
			using (var c = new TcpClient())
			{
				c.Connect(IPAddress.Loopback, Port);
				c.ReceiveTimeout = timeoutMs;
				var s = c.GetStream();
				var b = Encoding.UTF8.GetBytes(payload + (newline ? "\n" : ""));
				s.Write(b, 0, b.Length);
				if (!newline) c.Client.Shutdown(SocketShutdown.Send);
				return new StreamReader(s, Encoding.UTF8).ReadLine() ?? "<EOF>";
			}
		}
		catch (IOException) { return "<TIMEOUT>"; }
		catch (SocketException ex) { return "<SOCKET " + ex.SocketErrorCode + ">"; }
	}

	static void Expect(string name, string payload, string want, bool newline = true, bool xfail = false)
	{
		string got = Ask(payload, newline);
		Check(name, got == want, "sent " + Show(payload) + " -> " + Show(got) + " (want " + Show(want) + ")", xfail);
	}

	static string Show(string s) => "\"" + s.Replace("\r", "\\r").Replace("\n", "\\n") + "\"";

	static bool WaitFor(Func<bool> f, int ms)
	{
		var end = Clock.ElapsedMilliseconds + ms;
		while (Clock.ElapsedMilliseconds < end) { if (f()) return true; Thread.Sleep(50); }
		return f();
	}

	static void SelfTest()
	{
		Thread.Sleep(300);
		Check("listener starts on 127.0.0.1:" + Port, PortOpen() && CountLogs("listening on 127.0.0.1:" + Port) == 1, "'listening on' log lines: " + CountLogs("listening on"));

		// PING reads MBEditor._editorScene. Off-engine, MBEditor's static init (NativeObject) throws, so PING cannot answer here.
		bool engineOk = true;
		try { bool unused = TaleWorlds.MountAndBlade.MBEditor._editorScene != null; }
		catch (Exception ex)
		{
			engineOk = false;
			var inner = ex; while (inner.InnerException != null) inner = inner.InnerException;
			Console.WriteLine("INFO off-engine probe: evaluating MBEditor._editorScene != null throws " + ex.GetType().Name + " / innermost " + inner.GetType().FullName + ": " + inner.Message);
			Console.WriteLine("INFO probe stack: " + inner.StackTrace);
		}
		Expect("PING answers", "PING", "PONG noscene");
		Expect("ping lower-case", "ping", "PONG noscene");
		Expect("PING with CRLF", "PING\r", "PONG noscene");
		Expect("PING without newline then half-close", "PING", "PONG noscene", newline: false);
		Expect("RELOAD a b", "RELOAD a b", "OK queued 2");
		Expect("RELOAD bad name a/b", "RELOAD a/b", "ERR bad name");
		Expect("RELOAD bad name x;y", "RELOAD x;y", "ERR bad name");
		Expect("RELOAD one good one bad", "RELOAD good x;y", "ERR bad name");
		Expect("empty line", "", "ERR empty");
		Expect("whitespace line", "   ", "ERR empty");
		Expect("unknown command", "FOO bar", "ERR unknown command");
		Expect("RELOAD with no names", "RELOAD", "ERR need 1-256 names");
		Expect("RELOAD 300 names (cap 256)", "RELOAD " + string.Join(" ", Enumerable.Range(0, 300).Select(i => "n" + i)), "ERR need 1-256 names");

		// The one accepted job above (a b) must drain before timing-sensitive tests.
		bool drained = WaitFor(() => Processed() >= 1, 20000);
		Check("accepted jobs drain through ticks", drained, "processed " + Processed() + " of 1");

		// Idle client: connects, sends nothing. How long does the next client wait?
		using (var idle = new TcpClient())
		{
			idle.Connect(IPAddress.Loopback, Port);
			Thread.Sleep(200);
			var sw = Stopwatch.StartNew();
			string r = Ask("FOO");
			sw.Stop();
			Check("idle client delays others by <= 2.5s", r == "ERR unknown command" && sw.ElapsedMilliseconds <= 2500, "second client got " + Show(r) + " after " + sw.ElapsedMilliseconds + " ms (one thread-pool item per client)");
		}

		// Slow-drip client: one byte per second for 5 s, no newline. ReceiveTimeout is per read, so each byte may reset it.
		{
			var dribble = new TcpClient();
			dribble.Connect(IPAddress.Loopback, Port);
			bool done = false;
			new Thread(() => { try { for (int i = 0; i < 5 && !done; i++) { dribble.GetStream().WriteByte((byte)'R'); Thread.Sleep(1000); } } catch { } }) { IsBackground = true }.Start();
			Thread.Sleep(200);
			var sw = Stopwatch.StartNew();
			string r = Ask("FOO", timeoutMs: 15000);
			sw.Stop();
			done = true; dribble.Close();
			Check("slow-drip client delays others by <= 2.5s", sw.ElapsedMilliseconds <= 2500, "second client got " + Show(r) + " after " + sw.ElapsedMilliseconds + " ms (drip lasted 5 s)");
		}

		// Two RELOADs back to back: both names must reach a refresh (they may be coalesced into one job).
		int req0 = Requested(), ref0 = Processed();
		string r1 = Ask("RELOAD first_mesh"), r2 = Ask("RELOAD second_mesh");
		Check("two back-to-back RELOADs accepted", r1 == "OK queued 1" && r2 == "OK queued 1", Show(r1) + " / " + Show(r2));
		bool both = WaitFor(() => Processed() - ref0 >= 1
			&& Logs.Any(l => l.Contains("refresh") && l.Contains("first_mesh"))
			&& Logs.Any(l => l.Contains("refresh") && l.Contains("second_mesh")), 15000);
		Check("both RELOADs processed by ticks", both, "reimport-or-failed lines +" + (Requested() - req0) + ", swap lines +" + (Processed() - ref0));
		Check("tick loop survives engine exceptions", _tickThrows == 0 && _ticks > 0, "ticks=" + _ticks + ", exceptions escaping OnApplicationTick=" + _tickThrows);
		Expect("listener still answers after tick failures", "FOO", "ERR unknown command");

		Console.WriteLine("---- captured module log ----");
		foreach (var l in Logs) Console.WriteLine("LOG " + l);
		Console.WriteLine("---- end log ----");

		// Unload stops the listener and frees the port.
		_unload.Invoke(_sub, null);
		Thread.Sleep(500);
		var th = (Thread)typeof(BlenderLink.SubModule).GetField("_thread", BindingFlags.Instance | BindingFlags.NonPublic).GetValue(_sub);
		Check("unload: listener thread exits", !th.IsAlive, "thread alive = " + th.IsAlive);
		Check("unload: port refuses connections", !PortOpen(), "port open = " + PortOpen());
		try { var l = new TcpListener(IPAddress.Loopback, Port); l.Start(); l.Stop(); Check("unload: port can be re-bound", true, "bound and released"); }
		catch (Exception ex) { Check("unload: port can be re-bound", false, ex.Message); }
		_stopTicks = true;
	}
}
