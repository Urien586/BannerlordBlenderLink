using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using System.Reflection;
using TaleWorlds.Engine;
using TaleWorlds.Library;
using TaleWorlds.MountAndBlade;
using Path = System.IO.Path;

namespace BlenderLinkTest;

// In-engine test for BlenderLink in the normal game client (no Modding Kit).
// Runs only when this module is in the launch list. Loads the installed BlenderLink.dll,
// drives its real SwapMeshes / Handle / OnApplicationTick on a scene we build, writes
// <module>\result.txt line by line (flushed, "before X" markers for native crashes) and quits.
public class TestSubModule : MBSubModuleBase
{
	private static readonly string ModuleDir = Path.GetFullPath(Path.Combine(Path.GetDirectoryName(typeof(TestSubModule).Assembly.Location), "..", ".."));
	private StreamWriter _out;
	private int _ticks = -1;      // -1 until the initial screen is up
	private int _step;
	private int _fails;

	private Type _linkType;
	private MethodInfo _swap;
	private object _link;
	private MethodInfo _linkTick;
	private Scene _scene;
	private Scene _savedEditorScene;
	private GameEntity _a, _child, _other;
	private string _name, _otherName;
	private UIntPtr _ptrBeforeTick;
	private float _tickTime;
	private int _tickCalls;
	private int _quitAt;

	protected override void OnSubModuleLoad()
	{
		base.OnSubModuleLoad();
		_out = new StreamWriter(Path.Combine(ModuleDir, "result.txt"), false) { AutoFlush = true };
		W("start " + DateTime.Now.ToString("s") + " base=" + AppDomain.CurrentDomain.BaseDirectory);
	}

	protected override void OnBeforeInitialModuleScreenSetAsRoot()
	{
		base.OnBeforeInitialModuleScreenSetAsRoot();
		if (_ticks < 0) { _ticks = 0; W("initial screen reached"); }
	}

	protected override void OnApplicationTick(float dt)
	{
		base.OnApplicationTick(dt);
		if (_ticks < 0 || _step < 0) return;
		if (++_ticks < 60) return;
		try { Step(dt); }
		catch (Exception ex) { Fail("step " + _step + " threw: " + ex); _step = 99; }
	}

	private void Step(float dt)
	{
		switch (_step)
		{
			case 0: Setup(); _step = 1; break;
			case 1: CheckSwap(); _step = 2; break;
			case 2: StartTickPath(); _step = 3; break;
			case 3: if (DriveTickPath(dt)) _step = 4; break;
			case 4: CheckResourceModificationsDirect(); _step = 99; break;
			case 99: Finish(); _quitAt = _ticks + 60; _step = 100; break;
			// a few frames for the engine to drop the released native objects before quitting
			case 100: if (_ticks >= _quitAt) { W("before Utilities.QuitGame"); _step = -1; Utilities.QuitGame(); } break;
		}
	}

	private void Setup()
	{
		string dll = Path.GetFullPath(Path.Combine(ModuleDir, "..", "BlenderLink", "bin", "Win64_Shipping_wEditor", "BlenderLink.dll"));
		W("before LoadFrom " + dll);
		Assembly asm = Assembly.LoadFrom(dll);
		_linkType = asm.GetType("BlenderLink.SubModule", true);
		_swap = _linkType.GetMethod("SwapMeshes", BindingFlags.NonPublic | BindingFlags.Static);
		W("loaded " + asm.FullName + " mvid=" + asm.ManifestModule.ModuleVersionId + " SwapMeshes found=" + (_swap != null));

		W("before Scene.CreateNewScene");
		_scene = Scene.CreateNewScene(true, false, DecalAtlasGroup.All, "blenderlink_test");
		W("scene created valid=" + (_scene != null && _scene.Pointer != UIntPtr.Zero));

		W("before MetaMesh.GetAllMultiMeshes");
		var all = new List<MetaMesh>();
		MetaMesh.GetAllMultiMeshes(ref all);
		var names = all.Select(m => m.GetName()).Where(n => !string.IsNullOrEmpty(n) && n == n.ToLowerInvariant() && n != n.ToUpperInvariant()).Distinct().Take(400).ToList();
		W("GetAllMultiMeshes count=" + all.Count + " lowercase-named sample=" + string.Join(",", names.Take(5)));
		foreach (string n in names)
		{
			MetaMesh c = MetaMesh.GetCopy(n, false, true);
			if (c == null || c.MeshCount == 0) continue;
			if (_name == null) _name = n;
			else if (n != _name) { _otherName = n; break; }
		}
		W("chosen mesh=" + _name + " other=" + _otherName);
		if (_name == null || _otherName == null) throw new Exception("no usable vanilla meta mesh found");

		W("before entity creation");
		_a = MakeEntity(_name, new Vec3(1, 2, 3));
		_child = MakeEntity(_name, new Vec3(-4, 5, 6));
		_a.AddChild(_child);
		_other = MakeEntity(_otherName, new Vec3(7, 8, 9));
		var ents = new List<GameEntity>();
		_scene.GetEntities(ref ents);
		W("entities created; scene.GetEntities count=" + ents.Count + " RootEntityCount=" + _scene.RootEntityCount + " a.ChildCount=" + _a.ChildCount
			+ " child.Parent==a: " + (_child.Parent != null && _child.Parent.Pointer == _a.Pointer));
		W("GetEntities contains child: " + ents.Any(e => e.Pointer == _child.Pointer) + ", contains a: " + ents.Any(e => e.Pointer == _a.Pointer));
		W("a mesh name via GetMetaMesh(0).GetName(): '" + _a.GetMetaMesh(0).GetName() + "'");

		_savedEditorScene = MBEditor._editorScene;
		W("saved MBEditor._editorScene (was null: " + (_savedEditorScene == null) + ")");
		MBEditor._editorScene = _scene;
	}

	private GameEntity MakeEntity(string mesh, Vec3 origin)
	{
		GameEntity e = GameEntity.CreateEmpty(_scene);
		MetaMesh mm = MetaMesh.GetCopy(mesh);
		var f = MatrixFrame.Identity;
		f.rotation.RotateAboutUp(0.7f);
		f.origin = origin;
		mm.Frame = f;
		mm.SetFactor1(0xFF3366AAu);
		mm.SetFactor2Linear(0x80112233u); // SetFactor2 would overwrite factor 1 (engine quirk)
		mm.SetVectorArgument2(0.25f, 0.5f, 0.75f, 1f);
		e.AddMultiMesh(mm);
		return e;
	}

	// Probe: which getter does each factor setter feed? (SetFactor2 looked like it overwrote factor 1.)
	private void ProbeFactors()
	{
		void P(string what, Action<MetaMesh> set)
		{
			MetaMesh m = MetaMesh.GetCopy(_name);
			uint d1 = m.GetFactor1(), d2 = m.GetFactor2();
			set(m);
			W("PROBE " + what + ": default " + d1.ToString("X8") + "/" + d2.ToString("X8") + " -> GetFactor1=" + m.GetFactor1().ToString("X8") + " GetFactor2=" + m.GetFactor2().ToString("X8"));
		}
		P("SetFactor1(FF3366AA)", m => m.SetFactor1(0xFF3366AAu));
		P("SetFactor2(80112233)", m => m.SetFactor2(0x80112233u));
		P("SetFactor1Linear(FF3366AA)", m => m.SetFactor1Linear(0xFF3366AAu));
		P("SetFactor2Linear(80112233)", m => m.SetFactor2Linear(0x80112233u));
		P("SetFactor2 then SetFactor1", m => { m.SetFactor2(0x80112233u); m.SetFactor1(0xFF3366AAu); });
	}

	private void CheckSwap()
	{
		ProbeFactors();
		Snap a0 = new Snap(_a), c0 = new Snap(_child), o0 = new Snap(_other);
		W("before SwapMeshes([" + _name + "])");
		int n = (int)_swap.Invoke(null, new object[] { new[] { _name } });
		Snap a1 = new Snap(_a), c1 = new Snap(_child), o1 = new Snap(_other);
		W("SwapMeshes returned " + n);
		Check("parent: one component after swap", a1.Count == 1, a0 + " -> " + a1);
		Check("parent: name unchanged", a1.Name == _name, a1.Name);
		Check("parent: component pointer changed (fresh copy)", a1.Ptr != a0.Ptr, a0.Ptr + " -> " + a1.Ptr);
		Check("parent: meta mesh Frame preserved", Same(a0.Frame, a1.Frame), Fmt(a0.Frame) + " -> " + Fmt(a1.Frame));
		Check("parent: factor colours preserved", a1.F1 == a0.F1 && a0.F1 != 0xFFFFFFFFu && a0.F2 != 0xFFFFFFFFu && Near(a1.F2, a0.F2), a0.F1.ToString("X8") + "/" + a0.F2.ToString("X8") + " -> " + a1.F1.ToString("X8") + "/" + a1.F2.ToString("X8"));
		Check("parent: vector argument 2 preserved", a1.Arg2.Distance(a0.Arg2) < 1e-4f, a0.Arg2 + " -> " + a1.Arg2);
		W("INFO child entity swapped: " + (c1.Ptr != c0.Ptr) + " (" + c0 + " -> " + c1 + ")");
		Check("child: swapped too (nested prefab parts refresh)", c1.Ptr != c0.Ptr, c0 + " -> " + c1);
		Check("child: Frame preserved", Same(c0.Frame, c1.Frame), Fmt(c0.Frame) + " -> " + Fmt(c1.Frame));
		Check("other mesh entity untouched", o1.Ptr == o0.Ptr && o1.Count == 1 && o1.Name == _otherName, o0 + " -> " + o1);
		Check("return count equals swapped components", n == (a1.Ptr != a0.Ptr ? 1 : 0) + (c1.Ptr != c0.Ptr ? 1 : 0), "n=" + n);

		Snap a2pre = new Snap(_a);
		W("before SwapMeshes(upper-case name)");
		int nUp = (int)_swap.Invoke(null, new object[] { new[] { _name.ToUpperInvariant() } });
		Snap a2 = new Snap(_a);
		Check("case-insensitive match swaps", nUp >= 1 && a2.Ptr != a2pre.Ptr && a2.Name == _name, "n=" + nUp + " " + a2pre + " -> " + a2);

		W("before SwapMeshes(unknown name)");
		int nUnknown = (int)_swap.Invoke(null, new object[] { new[] { "blenderlink_no_such_mesh_xyz" } });
		Check("unknown name returns 0", nUnknown == 0, "n=" + nUnknown);
		int nEmpty = (int)_swap.Invoke(null, new object[] { new string[0] });
		Check("empty list returns 0", nEmpty == 0, "n=" + nEmpty);
	}

	private void StartTickPath()
	{
		_link = Activator.CreateInstance(_linkType);
		_linkTick = _linkType.GetMethod("OnApplicationTick", BindingFlags.NonPublic | BindingFlags.Instance);
		MethodInfo handle = _linkType.GetMethod("Handle", BindingFlags.NonPublic | BindingFlags.Instance);
		W("Handle(PING) -> " + handle.Invoke(_link, new object[] { "PING" }));
		W("Handle(RELOAD bad/name) -> " + handle.Invoke(_link, new object[] { "RELOAD bad/name" }));
		string r = (string)handle.Invoke(_link, new object[] { "RELOAD " + _name });
		Check("Handle(RELOAD name) queues", r == "OK queued 1", r);
		_ptrBeforeTick = new Snap(_a).Ptr;
	}

	private bool DriveTickPath(float dt)
	{
		if (_tickCalls == 0) W("before link tick #1 (calls Utilities.CheckResourceModifications in the client build)");
		_linkTick.Invoke(_link, new object[] { dt });
		_tickCalls++;
		if (_tickCalls == 1) W("link tick #1 returned");
		_tickTime += dt;
		UIntPtr now = new Snap(_a).Ptr;
		if (now != _ptrBeforeTick)
		{
			Check("tick path swapped the mesh", true, "after " + _tickCalls + " ticks, " + _tickTime.ToString("0.00") + " s");
			Check("tick path did not swap before the 1.5 s delay", _tickTime >= 1.5f - 0.001f, _tickTime.ToString("0.000") + " s");
			return true;
		}
		if (_tickTime > 6f) { Fail("tick path: no swap after " + _tickTime.ToString("0.0") + " s / " + _tickCalls + " ticks"); return true; }
		return false;
	}

	private void CheckResourceModificationsDirect()
	{
		W("before Utilities.CheckResourceModifications() (direct)");
		try { Utilities.CheckResourceModifications(); W("Utilities.CheckResourceModifications() returned (no exception)"); }
		catch (Exception ex) { W("Utilities.CheckResourceModifications() threw: " + ex.GetType().Name + ": " + ex.Message); }
	}

	private void Finish()
	{
		try { MBEditor._editorScene = _savedEditorScene; W("restored MBEditor._editorScene (null: " + (MBEditor._editorScene == null) + ")"); }
		catch (Exception ex) { W("restore failed: " + ex.Message); }
		try { _scene?.ClearAll(); } catch (Exception ex) { W("ClearAll failed: " + ex.Message); }
		_scene = null; _a = _child = _other = null; _link = null;
		GC.Collect(); GC.WaitForPendingFinalizers(); GC.Collect();
		W("DONE fails=" + _fails);
	}

	private struct Snap
	{
		public int Count; public string Name; public UIntPtr Ptr; public MatrixFrame Frame; public uint F1, F2; public Vec3 Arg2;
		public Snap(GameEntity e)
		{
			Count = e.MultiMeshComponentCount;
			MetaMesh m = Count > 0 ? e.GetMetaMesh(0) : null;
			Name = m?.GetName(); Ptr = m?.Pointer ?? UIntPtr.Zero; Frame = m != null ? m.Frame : MatrixFrame.Identity;
			F1 = m?.GetFactor1() ?? 0; F2 = m?.GetFactor2() ?? 0; Arg2 = m != null ? m.GetVectorArgument2() : Vec3.Zero;
		}
		public override string ToString() => "[" + Count + " " + Name + " 0x" + Ptr.ToUInt64().ToString("X") + "]";
	}

	// factor 2 goes back through SetFactor2Linear (gamma), allow +-1 per channel of rounding.
	private static bool Near(uint x, uint y) { for (int sh = 0; sh < 32; sh += 8) if (Math.Abs((int)((x >> sh) & 0xFF) - (int)((y >> sh) & 0xFF)) > 1) return false; return true; }

	private static bool Same(MatrixFrame x, MatrixFrame y) => x.origin.Distance(y.origin) < 1e-4f && x.rotation.f.Distance(y.rotation.f) < 1e-4f && x.rotation.s.Distance(y.rotation.s) < 1e-4f && x.rotation.u.Distance(y.rotation.u) < 1e-4f;
	private static string Fmt(MatrixFrame f) => "o=(" + f.origin.x.ToString("0.##") + "," + f.origin.y.ToString("0.##") + "," + f.origin.z.ToString("0.##") + ") s.x=" + f.rotation.s.x.ToString("0.###");

	private void Check(string what, bool ok, string detail)
	{
		if (!ok) _fails++;
		W((ok ? "PASS " : "FAIL ") + what + " | " + detail);
	}

	private void Fail(string what) { _fails++; W("FAIL " + what); }

	private void W(string line)
	{
		try { _out?.WriteLine(DateTime.Now.ToString("HH:mm:ss.fff") + " " + line); } catch { }
		Debug.Print("[BlenderLinkTest] " + line);
	}
}
