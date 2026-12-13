// SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
// P1-12 Cecil-stub compile tier: minimal declarations of the THIRD-PARTY API the in-VaM plugin uses
// (VaM's Assembly-CSharp, BepInEx, SimpleJSON, UnityEngine), so hosted CI can COMPILE bepinex/*.cs
// with NO proprietary DLLs. This is a type-shape contract, not an implementation: every member here
// is verified to exist in the real assemblies by scripts/stub_freshness.py (which needs the real
// DLLs and therefore runs locally), so the stub cannot drift into fiction.
//
// The local tier (scripts/build_plugin.py --check) still compiles against the REAL assemblies with
// VaM's own csc -- strictly stronger evidence, and the only tier that catches C#5-only violations.
// This stub tier adds per-push syntax/type coverage on a runner that has no VaM. Keep ASCII.
using System;
using System.Collections;
using System.Collections.Generic;

namespace UnityEngine
{
    public class Object
    {
        // P3-43 needs it: an AudioSourceControl's identity in VaM's own UI is its Object name (this
        // is what SuperController.GetAudioSourceControlNamesInAtom returns), so a report that
        // omitted it would name sources by index and be useless for pointing at one.
        public string name;

        // `ui tree`'s ref is `"ui_" + GetInstanceID()`. Real Unity ids are process-unique but not
        // sequential from 1 -- this stub only has to be UNIQUE PER OBJECT, which a counter gives for
        // free without claiming to reproduce Unity's actual numbering.
        static int _nextInstanceId = 1;
        readonly int _instanceId = _nextInstanceId++;

        public int GetInstanceID() { return _instanceId; }

        /// <summary>Test-only: put the counter back to a known start so one test's ids cannot leak
        /// into the next (Stub_ prefix keeps it out of stub_freshness's real-API check).</summary>
        public static void Stub_ResetInstanceIds() { _nextInstanceId = 1; }

        // P6-07: markers must be provably destroyed (a stray collider, an expired marker), so the
        // stub records it. Real Unity defers Destroy to the end of the frame and runs
        // DestroyImmediate at once; for a flag that difference does not matter.
        public bool Stub_Destroyed;

        public static void Destroy(Object obj) { if (obj != null) obj.Stub_Destroyed = true; }

        public static void DestroyImmediate(Object obj) { if (obj != null) obj.Stub_Destroyed = true; }
    }

    public class Coroutine
    {
        // Carries the routine so a test runner can honour `yield return StartCoroutine(inner)`, which
        // in real Unity WAITS for the inner coroutine. Without this the plugin's wrapping of VaM's own
        // AddAtomByType coroutine would appear to do nothing.
        public IEnumerator Routine;
    }

    /// <summary>UI gaps (c): real UnityEngine.Canvas (UIModule). Only its presence is read -- the
    /// topmost ancestor carrying one is the root canvas a row's `hierarchy` starts with.</summary>
    public class Canvas : Component
    {
    }

    public class MonoBehaviour : Component
    {
        public bool enabled { get; set; }

        /// <summary>G-041: real Unity's Behaviour.isActiveAndEnabled -- enabled AND its GameObject
        /// active in the hierarchy (what OnEnable/OnDisable, and so a SetDAZMorph's `isOn`, follow).</summary>
        public bool isActiveAndEnabled { get { return enabled && gameObject.activeInHierarchy; } }

        // Behaviour, not a constant: the C# unit tier (tests/csharp) drives coroutines by hand,
        // stepping MoveNext() so frame timing is deterministic and no Unity runtime is needed. A
        // stub that returned null here would also trip the plugin's own "did the coroutine start?"
        // guard, so returning a real handle is the faithful shape AND the testable one.
        public readonly List<IEnumerator> Stub_StartedCoroutines = new List<IEnumerator>();

        //: A host that cannot run coroutines (an inactive plugin object): StartCoroutine gives null.
        public bool Stub_StartCoroutineReturnsNull;

        public Coroutine StartCoroutine(IEnumerator routine)
        {
            if (Stub_StartCoroutineReturnsNull) return null;
            Stub_StartedCoroutines.Add(routine);
            return new Coroutine { Routine = routine };
        }
    }

    // Capture surface (coroutine op path). ReadPixels only returns the composited frame after a
    // WaitForEndOfFrame yield, which is the whole reason that path exists.
    public sealed class WaitForEndOfFrame { }

    // P4-17. WHERE A BODY PART ACTUALLY IS. A FreeControllerV3 is a HANDLE at a joint centre and is
    // NOT the anatomy: measured live, a Person's hipControl sat 2mm from another's penisTipControl
    // while the real pelvis and penis tip were 784mm apart. The rigidbody is the thing with a
    // position you can trust.
    //
    // `position` is settable in real Unity; it is READ-ONLY through this plugin (see AnatomyOps),
    // and the stub keeps a setter so a test can STAGE a pose rather than to invite writing one.
    public class Rigidbody
    {
        public string name;
        // A body with a velocity MOVES: position advances with it over SIMULATED time (Time.time),
        // so "settled" can be judged on displacement the way it is in VaM. Changing the velocity
        // rebases, so a body that stops stays where it got to.
        // Live 2026-10-09 (F5 re-check): a finger body (rIndex2) REPORTED a constant 2.72 deg/s that
        // it never acted on -- zoom shots 10 s apart were identical. Stub_VelocityMoves = false
        // models exactly that: a velocity that is reported but produces no motion.
        public bool Stub_VelocityMoves = true;
        Vector3 _position, _velocity;
        float _since;
        public Vector3 position
        {
            get { return Stub_VelocityMoves ? _position + _velocity * (Time.time - _since) : _position; }
            set { _position = value; _since = Time.time; }
        }
        public Vector3 velocity
        {
            get { return _velocity; }
            set { _position = position; _since = Time.time; _velocity = value; }
        }
        // P7-06: real `Rigidbody.rotation`. The stub's Quaternion is a placeholder (eulerAngles reads
        // zero), so snapshot tests assert positions and springs, not angles.
        public Quaternion rotation;
        public Transform transform;
        // Reported, not acted on: rotation is judged on the transform's axes (Transform.Stub_Axes).
        public Vector3 angularVelocity;
        public bool isKinematic;
        // Live finding F4: real Rigidbody is a Component, so it has a gameObject. A body on an
        // INACTIVE GameObject (a female Person's Gen2/Gen3) has no physics body and reads (0,0,0).
        public GameObject gameObject = new GameObject();
    }

    // P3-43. Unity's own audio source, hanging off VaM's AudioSourceControl. Third-party shim, so
    // it is out of stub_freshness's VaM-API scope -- but the MUTATION RECORDING is the point: mute
    // and volume are settable in real Unity, so a stub without recording setters could not tell a
    // read-only op from one that silences (or un-silences) the user's game.
    public class AudioClip
    {
        public string name;
        public float length;
    }

    public class AudioSource
    {
        public readonly List<string> Stub_Mutations = new List<string>();

        public AudioClip clip;
        public bool isPlaying;
        // G-037 item 4: the playback position in seconds (Unity's AudioSource.time). A getter and
        // setter in real Unity -- a write SEEKS -- so the setter is recorded like mute and volume,
        // and audio_info's read-only proof covers it (review M9). Stage it with Stub_StageTime.
        float _time;
        public float time
        {
            get { return _time; }
            set { Stub_Mutations.Add("time="); _time = value; }
        }
        public void Stub_StageTime(float t) { _time = t; }

        bool _mute;
        float _volume;

        public bool mute
        {
            get { return _mute; }
            set { Stub_Mutations.Add("mute="); _mute = value; }
        }

        public float volume
        {
            get { return _volume; }
            set { Stub_Mutations.Add("volume="); _volume = value; }
        }

        /// <summary>Stage state without recording a mutation, so a test does not poison its own
        /// evidence while setting up.</summary>
        public void Stub_Stage(bool muted, float vol)
        {
            _mute = muted;
            _volume = vol;
        }

        public void Play() { Stub_Mutations.Add("Play"); }
        public void Stop() { Stub_Mutations.Add("Stop"); }
    }

    // P3-09: the plugin-load poll waits real seconds, because VaM compiles the script on its own
    // schedule rather than per-frame. The unit tier drives the coroutine by hand, so the yield's
    // duration never actually elapses -- the stub only has to make the type exist.
    public sealed class WaitForSeconds
    {
        public readonly float Seconds;
        public WaitForSeconds(float seconds) { Seconds = seconds; }
    }

    public static class Application
    {
        /// <summary>Real `P Int32 targetFrameRate` (VaM sets 300). Settable for the unit tier.</summary>
        public static int targetFrameRate { get; set; }

        // Settable so a test can point the plugin's root resolution at a temp dir. In VaM this is a
        // read-only engine value; the setter exists only for the unit tier.
        public static string dataPath { get; set; }

        // P7-05. Real: `P Boolean isFocused` (read-only). Settable so a test can stage unfocused.
        public static bool isFocused = true;
    }

    public struct Vector2
    {
        // G-035: real Unity's public components (the export writes a mesh's UVs).
        public float x, y;
        public Vector2(float x, float y) { this.x = x; this.y = y; }
    }

    // G-035: real UnityEngine.Vector4 (Matrix4x4.GetColumn returns one).
    public struct Vector4
    {
        public float x, y, z, w;
        public Vector4(float x, float y, float z, float w) { this.x = x; this.y = y; this.z = z; this.w = w; }
    }

    /// <summary>G-035: real UnityEngine.Matrix4x4 -- the [row, column] indexer, GetColumn, TRS,
    /// MultiplyPoint3x4 and identity, with real math (the export's prop bake chooses a matrix by
    /// its error against the renderer's bounds, so a fake product would hide the choice).</summary>
    public struct Matrix4x4
    {
        public float m00, m01, m02, m03, m10, m11, m12, m13, m20, m21, m22, m23, m30, m31, m32, m33;

        public float this[int row, int column]
        {
            get
            {
                switch (row * 4 + column)
                {
                    case 0: return m00; case 1: return m01; case 2: return m02; case 3: return m03;
                    case 4: return m10; case 5: return m11; case 6: return m12; case 7: return m13;
                    case 8: return m20; case 9: return m21; case 10: return m22; case 11: return m23;
                    case 12: return m30; case 13: return m31; case 14: return m32; default: return m33;
                }
            }
            set
            {
                switch (row * 4 + column)
                {
                    case 0: m00 = value; break; case 1: m01 = value; break; case 2: m02 = value; break; case 3: m03 = value; break;
                    case 4: m10 = value; break; case 5: m11 = value; break; case 6: m12 = value; break; case 7: m13 = value; break;
                    case 8: m20 = value; break; case 9: m21 = value; break; case 10: m22 = value; break; case 11: m23 = value; break;
                    case 12: m30 = value; break; case 13: m31 = value; break; case 14: m32 = value; break; default: m33 = value; break;
                }
            }
        }

        public static Matrix4x4 identity
        {
            get { var m = new Matrix4x4(); m.m00 = m.m11 = m.m22 = m.m33 = 1f; return m; }
        }

        public Vector4 GetColumn(int i) { return new Vector4(this[0, i], this[1, i], this[2, i], this[3, i]); }

        public Vector3 MultiplyPoint3x4(Vector3 p)
        {
            return new Vector3(m00 * p.x + m01 * p.y + m02 * p.z + m03,
                               m10 * p.x + m11 * p.y + m12 * p.z + m13,
                               m20 * p.x + m21 * p.y + m22 * p.z + m23);
        }

        public static Matrix4x4 TRS(Vector3 pos, Quaternion q, Vector3 s)
        {
            float x = q.x, y = q.y, z = q.z, w = q.w;
            if (x == 0f && y == 0f && z == 0f && w == 0f) w = 1f;   // the stub's default Quaternion
            var m = new Matrix4x4();
            m.m00 = (1f - 2f * (y * y + z * z)) * s.x; m.m01 = 2f * (x * y - z * w) * s.y; m.m02 = 2f * (x * z + y * w) * s.z;
            m.m10 = 2f * (x * y + z * w) * s.x; m.m11 = (1f - 2f * (x * x + z * z)) * s.y; m.m12 = 2f * (y * z - x * w) * s.z;
            m.m20 = 2f * (x * z - y * w) * s.x; m.m21 = 2f * (y * z + x * w) * s.y; m.m22 = (1f - 2f * (x * x + y * y)) * s.z;
            m.m03 = pos.x; m.m13 = pos.y; m.m23 = pos.z; m.m33 = 1f;
            return m;
        }
    }

    public struct Rect
    {
        // P6-07: the pixel probe reads a 1x1 region; the stub must know WHICH region, or every point
        // would come back as the same pixel and a probe that ignored its coordinates would pass.
        public float x, y, width, height;

        public Rect(float x, float y, float width, float height)
        {
            this.x = x; this.y = y; this.width = width; this.height = height;
        }

        //: Unity's own test: min edges inside, max edges outside.
        public bool Contains(Vector2 point)
        {
            return point.x >= x && point.x < x + width && point.y >= y && point.y < y + height;
        }
    }

    public struct Color
    {
        public float r, g, b, a;
        public Color(float r, float g, float b, float a) { this.r = r; this.g = g; this.b = b; this.a = a; }
    }

    // G-035: real UnityEngine.Color32 (fields r, g, b, a; the four-byte constructor). The export's
    // textures are read as Color32[] and encoded off the main thread.
    public struct Color32
    {
        public byte r, g, b, a;
        public Color32(byte r, byte g, byte b, byte a) { this.r = r; this.g = g; this.b = b; this.a = a; }
    }

    public enum TextureFormat { RGB24 = 3, RGBA32 = 4 }
    public enum RenderTextureFormat { ARGB32 = 0 }
    public enum RenderTextureReadWrite { Default = 0, Linear = 1, sRGB = 2 }

    /// <summary>G-035: real UnityEngine.Mesh, the members the export reads.</summary>
    public class Mesh : Object
    {
        public Vector3[] vertices { get; set; }
        public Vector2[] uv { get; set; }
        public int vertexCount { get { return vertices == null ? 0 : vertices.Length; } }
        public bool isReadable { get { return Stub_Readable; } }
        public bool Stub_Readable = true;
        public readonly List<int[]> Stub_Triangles = new List<int[]>();
        public int subMeshCount { get { return Stub_Triangles.Count; } }
        public int[] GetTriangles(int submesh) { return (int[])Stub_Triangles[submesh].Clone(); }
    }

    /// <summary>G-035: real UnityEngine.ComputeBuffer (count, stride, GetData(Array)).</summary>
    public class ComputeBuffer
    {
        public int count { get { return Stub_Data == null ? 0 : Stub_Data.Length; } }
        public int stride { get { return Stub_Stride; } }
        public int Stub_Stride = 12;
        public Vector3[] Stub_Data;
        public void GetData(Array data) { Array.Copy(Stub_Data, data, Math.Min(Stub_Data.Length, data.Length)); }
    }

    // G-035: real Texture's width/height (virtual in Unity; Texture2D and RenderTexture override).
    // Stub_Pixels is the image a Blit copies and a ReadPixels reads back, so the export's texture
    // path can be followed from the source texture to the PNG.
    public class Texture : Object
    {
        int _tw, _th;
        public virtual int width { get { return _tw; } }
        public virtual int height { get { return _th; } }
        public Color32[] Stub_Pixels;
        /// <summary>Blit throws (a texture VaM released between gather and read-back).</summary>
        public bool Stub_ThrowOnBlit;
        public void Stub_SetSize(int w, int h) { _tw = w; _th = h; }
    }

    public class Texture2D : Texture
    {
        readonly int _w, _h;

        public Texture2D(int width, int height, TextureFormat format, bool mipChain)
        {
            _w = width; _h = height;
        }

        public override int width { get { return _w; } }
        public override int height { get { return _h; } }
        int _readX, _readY;
        Color32[] _read32;

        // P8-05: pixels are produced LAZILY (GetPixel, below), so a pixel source runs when the
        // image is ENCODED -- after a multi-angle op has moved on. ReadPixels is the moment a real
        // capture samples the frame; this hook lets a test observe the scene at that moment.
        public static Action Stub_OnReadPixels;

        public void ReadPixels(Rect source, int destX, int destY) { ReadPixels(source, destX, destY, true); }

        public void ReadPixels(Rect source, int destX, int destY, bool recalculateMipMaps)
        {
            if (Stub_OnReadPixels != null) Stub_OnReadPixels();
            _readX = (int)source.x - destX;
            _readY = (int)source.y - destY;
            RenderTexture act = RenderTexture.active;
            _read32 = act != null && act.Stub_Pixels != null ? (Color32[])act.Stub_Pixels.Clone() : null;
        }

        /// <summary>G-035: what ReadPixels read from the active render texture (a blitted source),
        /// else the pixel source below as bytes.</summary>
        public Color32[] GetPixels32()
        {
            if (_read32 != null) return (Color32[])_read32.Clone();
            var px = new Color32[_w * _h];
            for (int y = 0; y < _h; y++)
                for (int x = 0; x < _w; x++)
                {
                    Color c = GetPixel(x, y);
                    px[y * _w + x] = new Color32((byte)(c.r * 255f), (byte)(c.g * 255f), (byte)(c.b * 255f), (byte)(c.a * 255f));
                }
            return px;
        }

        public static int Stub_EncodePngCalls;
        public void Apply() { }

        // The unit tier drives the blank-frame guard through this: a flat value makes the guard fire,
        // a varying one makes it stay quiet. Default is deliberately VARYING, so a test must opt in
        // to blankness rather than getting it by accident.
        public static Func<int, int, Color> Stub_PixelSource;

        public Color GetPixel(int x, int y)
        {
            x += _readX;
            y += _readY;
            if (Stub_PixelSource != null) return Stub_PixelSource(x, y);
            var c = new Color();
            c.r = ((x * 7 + y * 13) % 255) / 255f;
            c.g = ((x * 3 + y * 5) % 255) / 255f;
            c.b = ((x + y) % 255) / 255f;
            return c;
        }

        // Real bytes so a capture test can assert a real file landed on disk. The leading signatures
        // are the true JPEG/PNG magic numbers, so a test (or a script) that sniffs format sees the
        // same thing it would from Unity.
        // P6-06: the burst strip copies each frame's pixels into one wide texture. Real Unity
        // signatures (Texture2D.GetPixels() / SetPixels(int,int,int,int,Color[])). SetPixels RECORDS
        // where each block lands, so a test can tell frames placed side by side from frames drawn
        // on top of each other -- which a stub that ignored the offsets could not.
        public static System.Collections.Generic.List<int[]> Stub_SetPixelsCalls;

        public Color[] GetPixels()
        {
            var px = new Color[_w * _h];
            for (int y = 0; y < _h; y++)
                for (int x = 0; x < _w; x++)
                    px[y * _w + x] = GetPixel(x, y);
            return px;
        }

        //: The setup panel's 1x1 fills (redesign 2026-12-04): recorded, so a test can see the colour.
        public Color Stub_SetPixelColour;
        public void SetPixel(int x, int y, Color color) { Stub_SetPixelColour = color; }

        public void SetPixels(int x, int y, int blockWidth, int blockHeight, Color[] colors)
        {
            if (Stub_SetPixelsCalls != null)
                Stub_SetPixelsCalls.Add(new[] { x, y, blockWidth, blockHeight });
        }

        public byte[] EncodeToJPG(int quality)
        {
            var b = new byte[256];
            b[0] = 0xFF; b[1] = 0xD8; b[2] = 0xFF;
            return b;
        }

        public byte[] EncodeToPNG()
        {
            Stub_EncodePngCalls++;
            var b = new byte[256];
            b[0] = 0x89; b[1] = 0x50; b[2] = 0x4E; b[3] = 0x47;
            b[4] = 0x0D; b[5] = 0x0A; b[6] = 0x1A; b[7] = 0x0A;
            return b;
        }
    }

    public class RenderTexture : Texture
    {
        int _w, _h;

        public RenderTexture() { }

        public RenderTexture(int width, int height, int depth) { _w = width; _h = height; }

        public override int width { get { return _w; } }
        public override int height { get { return _h; } }
        public static int Stub_Temporaries;

        public void Release() { }

        public static RenderTexture active { get; set; }
        public static RenderTexture GetTemporary(int width, int height, int depthBuffer) { return null; }
        // G-035: the export's sRGB read-back target (real overload, real enum values).
        public static RenderTexture GetTemporary(int width, int height, int depthBuffer,
            RenderTextureFormat format, RenderTextureReadWrite readWrite)
        {
            Stub_Temporaries++;
            Stub_LastReadWrite = readWrite;
            return new RenderTexture(width, height, depthBuffer);
        }
        public static RenderTextureReadWrite Stub_LastReadWrite;
        public static void ReleaseTemporary(RenderTexture temp) { if (temp != null) Stub_Temporaries--; }
    }

    public static class Graphics
    {
        public static void Blit(Texture source, RenderTexture dest)
        {
            if (source != null && source.Stub_ThrowOnBlit) throw new InvalidOperationException("texture released");
            if (dest != null) dest.Stub_Pixels = source == null || source.Stub_Pixels == null ? null : (Color32[])source.Stub_Pixels.Clone();
        }
        public static void Blit(Texture source, RenderTexture dest, Vector2 scale, Vector2 offset) { }
    }

    public static class Time
    {
        // Drivable in the unit tier: Coro advances frameCount once per MoveNext, so realtime moves
        // WITH the coroutine. That keeps the plugin's wall-clock timeouts (the honest way to bound
        // "how long am I willing to wait", since frame rate varies) testable deterministically --
        // otherwise a hand-stepped test of a 20s poll would have to spin for 20 real seconds.
        // P05-4 (c): advancing the clock fires Stub_FrameAdvanced, so per-frame VaM behaviour (an Off
        // controller following its body) happens BETWEEN a write and its read-back, as in VaM.
        static int _frameCount;
        public static System.Action Stub_FrameAdvanced;
        public static int frameCount
        {
            get { return _frameCount; }
            set
            {
                bool advanced = value > _frameCount;
                _frameCount = value;
                if (advanced && Stub_FrameAdvanced != null) Stub_FrameAdvanced();
            }
        }

        public const float AssumedFrameSeconds = 1f / 60f;

        // Real Unity's realtimeSinceStartup also advances WITHIN a frame (Time.time does not). Off by
        // default; a test that needs it (a coroutine that exits on its first frame -- review of P7-05)
        // sets Stub_IntraFrameAdvance, and every read then moves the clock that much.
        public static float Stub_IntraFrameAdvance;
        static float _intraFrame;
        public static float realtimeSinceStartup
        {
            get { _intraFrame += Stub_IntraFrameAdvance; return frameCount * AssumedFrameSeconds + _intraFrame; }
        }
        public static void Stub_ResetIntraFrame() { Stub_IntraFrameAdvance = 0f; _intraFrame = 0f; }

        // P7-05. Real Unity: `Time.time` is GAME time -- each frame advances it by
        // min(unscaledDeltaTime, maximumDeltaTime) x timeScale, so it falls behind real time when
        // frames are slow (VaM caps maximumDeltaTime at 2 physics steps). Modelled as real time x a
        // settable rate, so a test can stage the ~40% sim speed measured live.
        public static float Stub_SimRate = 1f;
        public static float time { get { return realtimeSinceStartup * Stub_SimRate; } }
        // P1-14 (b): the physics-step clock the motion driver ticks on (FixedUpdate). The stub derives it
        // from the same frame clock as `time`; real Unity advances it per physics step.
        public static float fixedTime { get { return time; } }
        // The physics step: one frame of sim time, as `time` advances (frameCount/60 x sim rate).
        public static float fixedDeltaTime { get { return AssumedFrameSeconds * Stub_SimRate; } }
    }

    public static class ScreenCapture
    {
        public static void CaptureScreenshot(string filename) { }
        public static void CaptureScreenshot(string filename, int superSize) { }
    }

    //: Unity's immediate-mode GUI, modelled with RECORDING rather than as a no-op (P4-14 state 1).
    //: A no-op would compile and prove nothing: the whole point of the link indicator is that it is
    //: drawn ONLY while disconnected, and a test can only check that by seeing what was drawn.
    public static class GUI
    {
        public static readonly List<string> Stub_Labels = new List<string>();
        //: Where each label in Stub_Labels was drawn (same order).
        public static readonly List<Rect> Stub_LabelRects = new List<Rect>();
        public static readonly List<string> Stub_Buttons = new List<string>();
        //: Where each button in Stub_Buttons was drawn (same order).
        public static readonly List<Rect> Stub_ButtonRects = new List<Rect>();
        //: The label of the button a test "clicks": the first button drawn with it returns true once.
        public static string Stub_Click;

        public static GUISkin skin = new GUISkin();

        public static void Label(Rect position, string text) { Stub_Labels.Add(text); Stub_LabelRects.Add(position); }
        public static void Label(Rect position, string text, GUIStyle style) { Label(position, text); }
        public static void Box(Rect position, string text) { }
        //: The badge's opaque fill (redesign 2026-12-04): where it was drawn.
        public static readonly List<Rect> Stub_BoxRects = new List<Rect>();
        public static void Box(Rect position, string text, GUIStyle style) { Stub_BoxRects.Add(position); }
        public delegate void WindowFunction(int id);
        public static int Stub_DragCalls;
        public static void DragWindow(Rect position) { Stub_DragCalls++; }
        //: Each window id brought to the front, in order.
        public static readonly List<int> Stub_BroughtToFront = new List<int>();
        public static void BringWindowToFront(int windowID) { Stub_BroughtToFront.Add(windowID); }
        public static bool Button(Rect position, string text)
        {
            Stub_Buttons.Add(text);
            Stub_ButtonRects.Add(position);
            if (Stub_Click == null || Stub_Click != text) return false;
            Stub_Click = null;
            return true;
        }
        public static bool Button(Rect position, string text, GUIStyle style) { return Button(position, text); }

        public static void Stub_Reset()
        {
            Stub_Labels.Clear();
            Stub_LabelRects.Clear();
            Stub_Buttons.Clear();
            Stub_ButtonRects.Clear();
            Stub_BoxRects.Clear();
            Stub_Click = null;
            Stub_DragCalls = 0;
            Stub_BroughtToFront.Clear();
        }
    }

    //: The legacy input manager: where the mouse is (bottom-left origin, like the real one) and
    //: how often input was reset (Configuration Manager's way of keeping a click off VaM's UI).
    public static class Input
    {
        public static Vector3 Stub_MousePosition;
        public static Vector3 mousePosition { get { return Stub_MousePosition; } }
        public static bool[] Stub_Held = new bool[3];
        public static bool[] Stub_Released = new bool[3];
        public static Vector2 Stub_ScrollDelta;
        public static bool GetMouseButton(int button) { return Stub_Held[button]; }
        public static bool GetMouseButtonUp(int button) { return Stub_Released[button]; }
        public static Vector2 mouseScrollDelta { get { return Stub_ScrollDelta; } }
        public static int Stub_ResetCalls;
        public static void ResetInputAxes() { Stub_ResetCalls++; }
        public static void Stub_Reset()
        {
            Stub_MousePosition = new Vector3(-1f, -1f, 0f);
            Stub_Held = new bool[3];
            Stub_Released = new bool[3];
            Stub_ScrollDelta = new Vector2(0f, 0f);
            Stub_ResetCalls = 0;
        }
    }

    //: Unity's values; only the two OnGUI passes matter here.
    public enum EventType { MouseDown = 0, MouseUp = 1, Repaint = 7, Layout = 8 }

    //: IMGUI's current event. A test sets `type` to drive the Layout and Repaint passes; a world
    //: starts on Layout, so a single OnGUI call reads the state and draws, as before.
    public class Event
    {
        public EventType type;
        public static Event current = new Event { type = EventType.Layout };
    }

    //: Spec 9b: the setup panel lays itself out with GUILayout (wrapping, auto height). Recorded
    //: like GUI, with a scripted click.
    public static class GUILayout
    {
        public static readonly List<string> Stub_Labels = new List<string>();
        public static readonly List<string> Stub_Buttons = new List<string>();
        public static string Stub_Click;

        public static void BeginArea(Rect screenRect) { }
        public static void EndArea() { }
        public static void BeginHorizontal(params GUILayoutOption[] options) { }
        public static void EndHorizontal() { }
        public static void FlexibleSpace() { }
        public static void Space(float pixels) { }
        public static void Label(string text, GUIStyle style, params GUILayoutOption[] options)
        {
            Stub_Labels.Add(text);
        }
        public static void Label(string text, params GUILayoutOption[] options) { Stub_Labels.Add(text); }
        public static bool Button(string text, GUIStyle style, params GUILayoutOption[] options)
        {
            Stub_Buttons.Add(text);
            if (Stub_Click == null || Stub_Click != text) return false;
            Stub_Click = null;
            return true;
        }
        public static bool Button(string text, params GUILayoutOption[] options) { return Button(text, (GUIStyle)null, options); }
        //: A scripted click on a toggle flips it, like a real one.
        public static bool Toggle(bool value, string text, params GUILayoutOption[] options)
        {
            if (Stub_Click == null || Stub_Click != text) return value;
            Stub_Click = null;
            return !value;
        }
        public static void BeginVertical(params GUILayoutOption[] options) { }
        public static GUILayoutOption MaxHeight(float height)
        { return new GUILayoutOption { Stub_Kind = "MaxHeight", Stub_Value = height }; }
        public static GUILayoutOption Height(float height)
        { return new GUILayoutOption { Stub_Kind = "Height", Stub_Value = height }; }
        //: A window draws its content at once here (Unity calls it back within the same pass).
        public static int Stub_WindowCalls;
        //: The rect each call was given; and, when set, where the "user" dragged it (returned once).
        public static readonly List<Rect> Stub_WindowRects = new List<Rect>();
        public static Rect? Stub_WindowMoveTo;
        public static float Stub_WindowHeight = 300f;
        public static Rect Window(int id, Rect screenRect, GUI.WindowFunction func, string text, GUIStyle style,
            params GUILayoutOption[] options)
        {
            Stub_WindowCalls++;
            Stub_WindowRects.Add(screenRect);
            func(id);
            //: A real window comes back with its laid-out height; a fixed one stands in for it.
            float h = screenRect.height > 0f ? screenRect.height : Stub_WindowHeight;
            if (Stub_WindowMoveTo.HasValue)
            {
                Rect to = Stub_WindowMoveTo.Value;
                return new Rect(to.x, to.y, screenRect.width, h);
            }
            return new Rect(screenRect.x, screenRect.y, screenRect.width, h);
        }
        public static void EndVertical() { }
        //: Never reset by Stub_Reset: a test compares it across draws.
        public static int Stub_WidthCalls;
        public static GUILayoutOption Width(float width)
        { Stub_WidthCalls++; return new GUILayoutOption { Stub_Kind = "Width", Stub_Value = width }; }
        //: The options the last scroll view was given.
        public static GUILayoutOption[] Stub_ScrollOptions;
        public static Vector2 BeginScrollView(Vector2 scrollPosition, params GUILayoutOption[] options)
        {
            Stub_ScrollOptions = options;
            return scrollPosition;
        }
        public static void EndScrollView() { }

        public static void Stub_Reset()
        {
            Stub_Labels.Clear(); Stub_Buttons.Clear(); Stub_Click = null; Stub_WindowCalls = 0;
            Stub_WindowRects.Clear(); Stub_WindowMoveTo = null; Stub_ScrollOptions = null;
        }
    }

    //: The real one keeps its kind and value internal; the stub shows them to tests.
    public sealed class GUILayoutOption
    {
        public string Stub_Kind;
        public float Stub_Value;
    }

    public enum TextClipping { Overflow = 0, Clip = 1 }

    public static class GUIUtility
    {
        public static string systemCopyBuffer { get; set; }
    }

    public enum FontStyle { Normal = 0, Bold = 1, Italic = 2, BoldAndItalic = 3 }

    public class RectOffset
    {
        public RectOffset() { }
        public RectOffset(int left, int right, int top, int bottom)
        {
            this.left = left; this.right = right; this.top = top; this.bottom = bottom;
        }
        public int left { get; set; }
        public int right { get; set; }
        public int top { get; set; }
        public int bottom { get; set; }
        public int horizontal { get { return left + right; } }
        public int vertical { get { return top + bottom; } }
    }

    public class GUIStyleState
    {
        public Texture2D background { get; set; }
        public Color textColor { get; set; }
    }

    public class GUIContent
    {
        public GUIContent(string text) { this.text = text; }
        public string text { get; set; }
    }

    public class GUIStyle
    {
        public GUIStyle() { }
        public GUIStyle(GUIStyle other)
        {
            if (other == null) return;
            fontSize = other.fontSize;
            wordWrap = other.wordWrap;
            fontStyle = other.fontStyle;
            clipping = other.clipping;
            padding = new RectOffset(other.padding.left, other.padding.right, other.padding.top, other.padding.bottom);
            margin = new RectOffset(other.margin.left, other.margin.right, other.margin.top, other.margin.bottom);
        }
        public int fontSize { get; set; }
        public bool wordWrap { get; set; }
        public FontStyle fontStyle { get; set; }
        readonly GUIStyleState _normal = new GUIStyleState();
        public GUIStyleState normal { get { return _normal; } set { } }
        RectOffset _padding = new RectOffset();
        RectOffset _margin = new RectOffset();
        public RectOffset padding { get { return _padding; } set { _padding = value ?? new RectOffset(); } }
        public RectOffset margin { get { return _margin; } set { _margin = value ?? new RectOffset(); } }
        public TextClipping clipping { get; set; }
        //: Roughly a proportional font: half the size per character, 1.6x for the line.
        public Vector2 CalcSize(GUIContent content)
        {
            int n = content == null || content.text == null ? 0 : content.text.Length;
            return new Vector2(n * fontSize * 0.5f, fontSize * 1.6f);
        }
        //: Wrapped at `width` (inside the padding) when wordWrap is on, like the real one.
        public float CalcHeight(GUIContent content, float width)
        {
            float line = fontSize * 1.6f;
            float textW = CalcSize(content).x;
            float inner = Math.Max(1f, width - padding.horizontal);
            int lines = wordWrap ? Math.Max(1, (int)Math.Ceiling(textW / inner)) : 1;
            return lines * line + padding.vertical;
        }
    }

    public class GUISkin
    {
        public GUIStyle label = new GUIStyle();
        public GUIStyle button = new GUIStyle();
        public GUIStyle box = new GUIStyle();
    }

    public static class Screen
    {
        // Non-zero defaults so the unit tier's capture path produces a real-shaped image; settable so
        // a test can pin the dimensions it asserts on.
        public static int width { get; set; }
        public static int height { get; set; }

        static Screen() { width = 1280; height = 720; }
    }

    public static class SystemInfo
    {
        // Real Unity returns a GraphicsDeviceType ENUM, never null; gpu_info calls .ToString() on
        // it. NULL by default here (no test needed it before), so a test that reaches gpu_info
        // stages a value -- the wire-fixture world does (WireWorld.cs).
        public static object Stub_GraphicsDeviceType;
        public static object graphicsDeviceType { get { return Stub_GraphicsDeviceType; } }
        public static string graphicsDeviceName { get { return null; } }
        public static bool supportsAsyncGPUReadback { get { return false; } }
        public static bool supportsComputeShaders { get { return false; } }
    }

    // Minimal geometry/physics shapes the camera ops use (P3-02). Type-shape only.
    public struct Vector3
    {
        public float x, y, z;

        public Vector3(float x, float y, float z) { this.x = x; this.y = y; this.z = z; }

        public static Vector3 zero { get { return new Vector3(0f, 0f, 0f); } }
        // G-035: real Unity's `one`, Min/Max and its APPROXIMATE == (sqrMagnitude of the
        // difference under 9.99999944E-11) -- the export reads `verts[0] == Vector3.zero` as
        // "not populated".
        public static Vector3 one { get { return new Vector3(1f, 1f, 1f); } }
        public static Vector3 Min(Vector3 a, Vector3 b) { return new Vector3(Math.Min(a.x, b.x), Math.Min(a.y, b.y), Math.Min(a.z, b.z)); }
        public static Vector3 Max(Vector3 a, Vector3 b) { return new Vector3(Math.Max(a.x, b.x), Math.Max(a.y, b.y), Math.Max(a.z, b.z)); }
        public static bool operator ==(Vector3 a, Vector3 b) { return (a - b).sqrMagnitude < 9.99999944E-11f; }
        public static bool operator !=(Vector3 a, Vector3 b) { return !(a == b); }
        public override bool Equals(object o) { return o is Vector3 && this == (Vector3)o; }
        public override int GetHashCode() { return x.GetHashCode() ^ (y.GetHashCode() << 2) ^ (z.GetHashCode() >> 2); }

        // REAL, for the same reason the operators below are (see the note there). A constant-zero
        // magnitude is not merely imprecise, it CHANGES CONTROL FLOW: the occlusion spring-arm
        // early-returns on `dist < 1e-4f`, so every cast in the camera engine was skipped and the
        // whole occlusion path was unreachable from the unit tier.
        public float magnitude { get { return (float)Math.Sqrt(x * x + y * y + z * z); } }

        public float sqrMagnitude { get { return x * x + y * y + z * z; } }

        public Vector3 normalized
        {
            get
            {
                float m = magnitude;
                return m < 1e-9f ? new Vector3() : new Vector3(x / m, y / m, z / m);
            }
        }

        public static Vector3 up { get { return new Vector3(0f, 1f, 0f); } }
        public static Vector3 right { get { return new Vector3(1f, 0f, 0f); } }

        public static Vector3 Cross(Vector3 a, Vector3 b)
        {
            return new Vector3(a.y * b.z - a.z * b.y,
                               a.z * b.x - a.x * b.z,
                               a.x * b.y - a.y * b.x);
        }

        public static float Dot(Vector3 a, Vector3 b) { return a.x * b.x + a.y * b.y + a.z * b.z; }

        // VaM's own Unity, from its IL: Acos(Clamp(Dot(from.normalized, to.normalized), -1, 1)) in
        // degrees -- so a ZERO vector (normalized to zero) gives 90, not 0.
        public static float Angle(Vector3 from, Vector3 to)
        {
            float c = Dot(from.normalized, to.normalized);
            if (c > 1f) c = 1f;
            if (c < -1f) c = -1f;
            return (float)(Math.Acos(c) * 57.29578);
        }

        // Real arithmetic: the C# unit tier asserts on the DRIFT between where a controller was asked
        // to go and where it ended up, so a stubbed-constant distance would make every held/not-held
        // assertion vacuous.
        public static float Distance(Vector3 a, Vector3 b)
        {
            float dx = a.x - b.x, dy = a.y - b.y, dz = a.z - b.z;
            return (float)Math.Sqrt(dx * dx + dy * dy + dz * dz);
        }
        // REAL arithmetic. These were identity placeholders while the stub only had to type-check, and
        // became lies the moment the unit tier executed them: a delta move computed `target += delta`
        // and got `target` back unchanged, so a relative nudge silently did nothing while every type
        // check still passed. Same failure as Mathf.Max returning a constant 0.
        public static Vector3 operator +(Vector3 a, Vector3 b)
        {
            return new Vector3 { x = a.x + b.x, y = a.y + b.y, z = a.z + b.z };
        }

        public static Vector3 operator -(Vector3 a, Vector3 b)
        {
            return new Vector3 { x = a.x - b.x, y = a.y - b.y, z = a.z - b.z };
        }

        public static Vector3 operator *(Vector3 a, float f)
        {
            return new Vector3 { x = a.x * f, y = a.y * f, z = a.z * f };
        }

        public static Vector3 operator /(Vector3 a, float f)
        {
            return new Vector3 { x = a.x / f, y = a.y / f, z = a.z / f };
        }
    }

    public struct Quaternion
    {
        // G-036: real Unity's public components and 4-float constructor (the frame trace writes them).
        public float x, y, z, w;
        public Quaternion(float x, float y, float z, float w) { this.x = x; this.y = y; this.z = z; this.w = w; }
        public Vector3 eulerAngles { get { return new Vector3(); } }
        // G-033 C-30: the up hint is recorded, so a test can prove a straight-down look never
        // passes an up parallel to the view (the degenerate case).
        public static Vector3 Stub_LastLookForward, Stub_LastLookUp;
        public static Quaternion LookRotation(Vector3 forward, Vector3 up)
        {
            Stub_LastLookForward = forward;
            Stub_LastLookUp = up;
            return new Quaternion();
        }
        public static Quaternion Euler(Vector3 euler) { return new Quaternion(); }
        public static Quaternion Euler(float x, float y, float z) { return new Quaternion(); }
        // P7-07: real Unity composes rotations with *. Placeholder like the rest of this struct.
        public static Quaternion operator *(Quaternion a, Quaternion b) { return new Quaternion(); }
        // Placeholder like the rest: rotation correctness is NOT unit-testable on this stub (P7-07's
        // rotation check is a LIVE item -- see PoseApplyTests).
        public static float Angle(Quaternion a, Quaternion b) { return 0f; }
    }

    // REAL math, not constants. These were placeholders while the stub only had to type-check, but
    // the C# unit tier executes them: Mathf.Max returning 0 made the capture downscale to a 0x0
    // texture, so every blank-frame sample hit the same pixel and a perfectly good frame was
    // reported blank. A stub that is executed has to be arithmetically honest.
    public static class Mathf
    {
        public const float Deg2Rad = 0.0174532924f;
        public static float Max(float a, float b) { return a > b ? a : b; }
        public static float Min(float a, float b) { return a < b ? a : b; }
        // Real Unity has int overloads; without them the pixel arithmetic in CaptureOps silently
        // widens to float and fails to compile at the assignment. Keep both.
        public static int Max(int a, int b) { return a > b ? a : b; }
        public static int Min(int a, int b) { return a < b ? a : b; }
        public static int RoundToInt(float f) { return (int)Math.Round(f); }
        // P4-21: real trig for the subject-relative camera read. Constants here would make
        // every azimuth/elevation identical, so the conversion could not be tested at all.
        public const float Rad2Deg = 57.29578f;
        public static float Atan2(float y, float x) { return (float)Math.Atan2(y, x); }
        public static float Sin(float f) { return (float)Math.Sin(f); }
        public static float Cos(float f) { return (float)Math.Cos(f); }
        public static float Tan(float f) { return (float)Math.Tan(f); }
        public static float Abs(float f) { return Math.Abs(f); }
        public static float Clamp(float v, float lo, float hi) { return v < lo ? lo : (v > hi ? hi : v); }
    }

    public class GameObject : Object
    {
        // Real Unity semantics: activeSelf is read-only and SetActive is what moves it. Implementing
        // that faithfully (rather than returning a constant) is what lets the unit tier assert the
        // monitor-UI hide/restore policy, which is keyed entirely on this flag.
        public bool activeSelf { get; private set; }

        // `ui tree` skips a widget whose GameObject is not `activeInHierarchy` -- real Unity's
        // "this AND every ancestor is active" flag. The stub does not model a parent chain, so a
        // test drives this directly rather than through SetActive/activeSelf, which only ever
        // covers "this object alone" and could not stage "a visible object under a hidden panel".
        // Defaults true so a staged object is visible unless a test says otherwise, matching
        // activeSelf's own default.
        public bool Stub_ActiveInHierarchy = true;

        // P05-4 (a), audit 05 I7 a: COMPUTED, as in real Unity -- this object's activeSelf AND every
        // ancestor's (through transform.parent). It used to return the free flag alone, so a widget
        // under a closed panel still read active and "opened but hidden" was unmodellable.
        // Stub_ActiveInHierarchy stays as an extra AND for tests that stage an outcome directly.
        public bool activeInHierarchy
        {
            get
            {
                if (!Stub_ActiveInHierarchy || !activeSelf) return false;
                Transform p = _transform != null ? _transform.parent : null;
                for (int depth = 0; p != null && depth < 256; depth++)
                {
                    GameObject owner = p.Stub_BoundGameObject;
                    if (owner != null)
                        return owner.activeInHierarchy;
                    p = p.parent;   // an unbound Transform carries no active state of its own
                }
                return true;
            }
        }

        public GameObject() { activeSelf = true; }

        public void SetActive(bool value) { activeSelf = value; }

        // P6-07 markers. Real Unity: CreatePrimitive adds a collider and a renderer; the marker op
        // removes the collider at once. Every created object is recorded so a test can inspect it.
        public static readonly List<GameObject> Stub_Created = new List<GameObject>();
        readonly List<Component> _components = new List<Component>();
        Transform _transform;

        public Transform transform
        {
            get
            {
                if (_transform == null)
                {
                    _transform = new Transform();
                    _transform.Stub_BindGameObject(this);   // P05-4 (a): the real two-way link
                }
                return _transform;
            }
        }

        public static GameObject CreatePrimitive(PrimitiveType type)
        {
            var go = new GameObject();
            go._components.Add(new Collider());
            go._components.Add(new Renderer());
            Stub_Created.Add(go);
            return go;
        }

        public T GetComponent<T>() where T : Component
        {
            for (int i = 0; i < _components.Count; i++)
            {
                var c = _components[i] as T;
                if (c != null && !c.Stub_Destroyed) return c;
            }
            return null;
        }

        /// <summary>P7-08: stage a component on this object (e.g. a body's ConfigurableJoint).</summary>
        public void Stub_AddComponent(Component c) { _components.Add(c); }

        /// <summary>Real Unity: every T on this object and its children, in order; with
        /// includeInactive false an inactive object yields nothing. Children are each staged
        /// component's Stub_Children (BepInEx plugins all share one GameObject; app scope).</summary>
        public T[] GetComponentsInChildren<T>(bool includeInactive) where T : class
        {
            var found = new List<T>();
            if (!includeInactive && !activeInHierarchy) return found.ToArray();
            for (int i = 0; i < _components.Count; i++)
            {
                if (_components[i].Stub_Destroyed) continue;
                var many = _components[i].GetComponentsInChildren<T>(includeInactive);
                for (int j = 0; j < many.Length; j++) if (!found.Contains(many[j])) found.Add(many[j]);
            }
            return found.ToArray();
        }

        /// <summary>UI gaps (c): the first staged component assignable to T (unconstrained, as
        /// GetComponentInParent is), for the parent-chain walk.</summary>
        public object Stub_FirstComponentOf<T>()
        {
            for (int i = 0; i < _components.Count; i++)
                if (_components[i] is T && !_components[i].Stub_Destroyed) return _components[i];
            return null;
        }

        /// <summary>Real Unity: every component of type T on this object, in order (a VaM body can
        /// carry BOTH its natural joint and a controller's drive joint).</summary>
        public T[] GetComponents<T>() where T : Component
        {
            var found = new List<T>();
            for (int i = 0; i < _components.Count; i++)
            {
                var c = _components[i] as T;
                if (c != null && !c.Stub_Destroyed) found.Add(c);
            }
            return found.ToArray();
        }
    }

    // P7-08. Real Unity (probe_api.ps1 -Type ConfigurableJoint -Asm UnityEngine.PhysicsModule):
    // limits are SoftJointLimit structs whose `.limit` is in DEGREES about the joint's own axes.
    public struct SoftJointLimit
    {
        public float limit;
    }

    public enum ConfigurableJointMotion { Locked = 0, Limited = 1, Free = 2 }

    public class Joint : Component
    {
        public Rigidbody connectedBody;
        public Vector3 axis;
    }

    public class ConfigurableJoint : Joint
    {
        public Vector3 secondaryAxis;
        public ConfigurableJointMotion angularXMotion, angularYMotion, angularZMotion;
        public SoftJointLimit lowAngularXLimit, highAngularXLimit, angularYLimit, angularZLimit;
    }

    public enum PrimitiveType { Sphere = 0, Capsule = 1, Cylinder = 2, Cube = 3, Plane = 4, Quad = 5 }

    public class Renderer : Component
    {
        public Material material { get; set; }
        // G-035: the export reads these on a prop's renderers.
        public bool enabled = true;
        public Material[] sharedMaterials { get; set; }
        public Bounds bounds { get; set; }
    }

    public class MeshRenderer : Renderer { }

    public class MeshFilter : Component
    {
        public Mesh sharedMesh { get; set; }
    }

    /// <summary>G-035: BakeMesh writes the current skinned pose into the given mesh
    /// (Stub_Baked = the vertices it would bake).</summary>
    public class SkinnedMeshRenderer : Renderer
    {
        public Mesh sharedMesh { get; set; }
        public Vector3[] Stub_Baked;
        public void BakeMesh(Mesh mesh)
        {
            mesh.vertices = Stub_Baked;
            mesh.uv = sharedMesh == null ? null : sharedMesh.uv;
            mesh.Stub_Triangles.Clear();
            if (sharedMesh != null) mesh.Stub_Triangles.AddRange(sharedMesh.Stub_Triangles);
        }
    }

    public class Shader : Object
    {
        /// <summary>Which shader names exist in this "build". Real Unity returns null for a shader
        /// that was not included in the player build -- the reason markers report drawsOnTop.</summary>
        public static List<string> Stub_Available =
            new List<string> { "Hidden/Internal-Colored", "Unlit/Color" };

        public static Shader Find(string name)
        {
            return Stub_Available.Contains(name) ? new Shader { name = name } : null;
        }
    }

    public class Material : Object
    {
        public readonly Dictionary<string, int> Stub_Ints = new Dictionary<string, int>();
        public Shader shader;
        public int renderQueue { get; set; }

        public Material(Shader shader) { this.shader = shader; }

        // G-035: the export reads a material's main texture and _Color.
        public readonly Dictionary<string, Texture> Stub_Textures = new Dictionary<string, Texture>();
        public bool Stub_HasColor;
        public Color color { get; set; }
        public bool HasProperty(string name)
        {
            return name == "_Color" ? Stub_HasColor : Stub_Textures.ContainsKey(name);
        }
        public Texture GetTexture(string name)
        {
            Texture t;
            return Stub_Textures.TryGetValue(name, out t) ? t : null;
        }

        public void SetInt(string name, int value) { Stub_Ints[name] = value; }

        public void SetColor(string name, Color value) { }
    }

    /// <summary>Unity's own enum. RequireReceiver THROWS when nothing answers; the bindings sweep
    /// uses DontRequireReceiver precisely because most objects will not.</summary>
    public enum SendMessageOptions { RequireReceiver = 0, DontRequireReceiver = 1 }

    public class Component : Object
    {
        GameObject _go;
        Transform _transform;

        /// <summary>P6-04: components a test hangs "below" this one, so GetComponentInChildren
        /// finds e.g. a Person's DAZCharacterRun. Empty by default: nothing is found.</summary>
        public readonly System.Collections.Generic.List<Component> Stub_Children =
            new System.Collections.Generic.List<Component>();

        /// <summary>P7-08: non-Component children (this stub's Rigidbody is a plain class), so a
        /// test can hang bodies under a Person's PhysicsModel transform.</summary>
        public readonly System.Collections.Generic.List<object> Stub_ChildObjects =
            new System.Collections.Generic.List<object>();

        // P7-07: the plural, over the same children model (real Unity includes self). Constrained to
        // `class` (real Unity's is unconstrained) so a Rigidbody can be found (P7-08).
        // Real Unity's no-argument form SKIPS INACTIVE GameObjects (includeInactive = false) -- a
        // female's Gen1-3 bodies, an atom that is off (review of P7-08: the stub returned them all).
        public T[] GetComponentsInChildren<T>() where T : class
        {
            var found = new System.Collections.Generic.List<T>();
            if (!gameObject.activeInHierarchy) return found.ToArray();
            var self = this as T;
            if (self != null) found.Add(self);
            for (int i = 0; i < Stub_Children.Count; i++)
            {
                var c = Stub_Children[i] as T;
                if (c != null && Stub_Children[i].gameObject.activeInHierarchy) found.Add(c);
            }
            for (int i = 0; i < Stub_ChildObjects.Count; i++)
            {
                var c = Stub_ChildObjects[i] as T;
                var rb = Stub_ChildObjects[i] as Rigidbody;
                bool active = rb == null || rb.gameObject == null || rb.gameObject.activeInHierarchy;
                if (c != null && active) found.Add(c);
            }
            return found.ToArray();
        }

        /// <summary>P1-6 (d): real Unity's `GetComponentsInChildren&lt;T&gt;(bool includeInactive)`,
        /// over the same staged children. With `true` an inactive child is included -- which is the
        /// point: the op finds the atom's tab selectors and then judges `activeInHierarchy` itself.
        /// Walks staged children RECURSIVELY (a selector sits several levels below its panel root).</summary>
        public T[] GetComponentsInChildren<T>(bool includeInactive) where T : class
        {
            var found = new System.Collections.Generic.List<T>();
            Stub_CollectInChildren(this, includeInactive, found, 0);
            return found.ToArray();
        }

        static void Stub_CollectInChildren<T>(Component c, bool includeInactive,
            System.Collections.Generic.List<T> found, int depth) where T : class
        {
            if (depth > 64 || (!includeInactive && !c.gameObject.activeInHierarchy)) return;
            var self = c as T;
            if (self != null) found.Add(self);
            for (int i = 0; i < c.Stub_Children.Count; i++)
                Stub_CollectInChildren(c.Stub_Children[i], includeInactive, found, depth + 1);
        }

        public T GetComponentInChildren<T>() where T : Component
        {
            var self = this as T;
            if (self != null) return self;
            for (int i = 0; i < Stub_Children.Count; i++)
            {
                var c = Stub_Children[i] as T;
                if (c != null) return c;
            }
            return null;
        }

        public GameObject gameObject
        {
            get
            {
                if (_go == null) _go = new GameObject();
                return _go;
            }
        }

        /// <summary>Real Unity: a Component's GetComponent looks on its own GameObject (G-018 reads a
        /// sphere's SelectTarget off the Transform VaM keeps in selectionInstances).</summary>
        public T GetComponent<T>() where T : Component { return gameObject.GetComponent<T>(); }

        // P05-4 (a): the GameObject that OWNS this component, when the stub knows it. Unbound
        // components (the many `new Transform()` fixtures) keep the old lazily-created object.
        GameObject _boundGo;
        public GameObject Stub_BoundGameObject { get { return _boundGo; } }
        public void Stub_BindGameObject(GameObject go) { _boundGo = go; _go = go; }

        // Declared HERE, matching real Unity, where every Component has one and nothing redeclares it.
        // Subclasses used to shadow this with a null-returning property, which both produced CS0108
        // hiding warnings and made the transform untestable.
        public virtual Transform transform
        {
            get
            {
                // P05-4 (a): as in Unity, a component's transform IS its GameObject's transform (and a
                // Transform's is itself), so the parent chain activeInHierarchy walks is one graph.
                if (_transform == null)
                    _transform = this is Transform ? (Transform)this : gameObject.transform;
                return _transform;
            }
        }

        // The occlusion engine resolves "whose collider is this?" ONLY through this parent-walk (a
        // Person is many bodies, so a rigidbody match misses most of them). A stub that always
        // returned default made every collider ownerless, which is precisely the case the engine
        // treats as "a non-subject blocker" -- so the whole subject-skip branch was untestable.
        public object Stub_Parent;

        public T GetComponentInParent<T>()
        {
            if (Stub_Parent is T) return (T)Stub_Parent;
            // UI gaps (c): real Unity searches this GameObject, then EVERY ancestor's. A component
            // finds what is staged on a bound GameObject up the transform chain (Stub_AddComponent);
            // an unbound fixture has none, so it still returns default as before.
            Transform t = transform;
            for (int depth = 0; t != null && depth < 256; depth++, t = t.parent)
            {
                GameObject go = t.Stub_BoundGameObject;
                if (go == null) continue;
                object hit = go.Stub_FirstComponentOf<T>();
                if (hit != null) return (T)hit;
            }
            return default(T);
        }

        // P4-29. Unity dispatches SendMessage to a PUBLIC method of that name on any component of
        // the GameObject, and does NOTHING when no such method exists and the caller passed
        // DontRequireReceiver. That "does nothing" case is the important one to model honestly:
        // most plugins are NOT actions providers, so the bindings sweep messages many objects that
        // will never answer, and a stub that always answered would make the sweep look universal.
        //
        // Set Stub_MessageHandler to model a component that HAS the method; leave it null to model
        // one that does not. Nothing is dispatched by type-name matching here, because the stub has
        // no method table -- the handler IS the staged method.
        public System.Action<string, object> Stub_MessageHandler;

        /// <summary>Every (method, arg) this object was messaged with, so a test can prove the
        /// sweep really reached an object it claims to have probed.</summary>
        public readonly List<KeyValuePair<string, object>> Stub_MessagesReceived =
            new List<KeyValuePair<string, object>>();

        /// <summary>The options each SendMessage carried. Recorded because the CHOICE is invisible
        /// to a caller that swallows exceptions -- and getting it wrong means one thrown exception
        /// per non-provider on every sweep, inside VaM, logged.</summary>
        public readonly List<SendMessageOptions> Stub_MessageOptions = new List<SendMessageOptions>();

        public void SendMessage(string methodName, object value, SendMessageOptions options)
        {
            Stub_MessagesReceived.Add(new KeyValuePair<string, object>(methodName, value));
            Stub_MessageOptions.Add(options);
            if (Stub_MessageHandler != null) Stub_MessageHandler(methodName, value);
            else if (options == SendMessageOptions.RequireReceiver)
                throw new System.Exception(
                    "SendMessage " + methodName + " has no receiver");   // as real Unity does
        }

        public T[] GetComponents<T>() { return new T[0]; }

        // Task 12 (the plugin-side library announces itself to Keybindings with it). Recorded the
        // same way as SendMessage; a broadcast with no receiver never throws here, as with
        // DontRequireReceiver in real Unity.
        public void BroadcastMessage(string methodName, object value, SendMessageOptions options)
        {
            Stub_MessagesReceived.Add(new KeyValuePair<string, object>(methodName, value));
            Stub_MessageOptions.Add(options);
            if (Stub_MessageHandler != null) Stub_MessageHandler(methodName, value);
        }
    }

    /// <summary>G-024: real UnityEngine.RectTransform (CoreModule, base Transform; probe_api
    /// 2026-11-15): `P Rect rect`, `P Vector2 pivot`, `M Void GetWorldCorners(Vector3[])` -- corners
    /// bottom-left, top-left, top-right, bottom-right. Tests stage the corners directly.</summary>
    public class RectTransform : Transform
    {
        public Rect rect { get; set; }
        public Vector2 pivot { get; set; }
        public Vector3[] Stub_Corners = new Vector3[4];
        public void GetWorldCorners(Vector3[] fourCornersArray)
        {
            for (int i = 0; i < 4; i++) fourCornersArray[i] = Stub_Corners[i];
        }
    }

    public class Transform : Component
    {
        /// <summary>P7-08: real Unity's Find(path) over a staged path table (null when absent).</summary>
        public readonly Dictionary<string, Transform> Stub_Find = new Dictionary<string, Transform>();

        public Transform Find(string path)
        {
            Transform t;
            return Stub_Find.TryGetValue(path, out t) ? t : null;
        }

        /// <summary>P4-19: let a test model a HOLD SPRING that cancels part of an incremental move.
        /// Reported live: the same commanded 0.05m achieved 100% on the root and 10% on a sprung
        /// controller. Without a seam the unit tier can only model a transform that keeps whatever
        /// it is given, so "achieved != commanded" would be untestable and the warning that reports
        /// it could never be shown to fire.</summary>
        public System.Func<Vector3, Vector3> Stub_OnPositionSet;

        Vector3 _position;

        public Vector3 position
        {
            get { return _position; }
            set { _position = Stub_OnPositionSet == null ? value : Stub_OnPositionSet(value); }
        }

        public Quaternion rotation { get; set; }
        /// <summary>G-035: real Transform.localToWorldMatrix (read-only there). The stub's is the
        /// position + rotation (unit scale) unless a test stages one.</summary>
        public Matrix4x4? Stub_LocalToWorld;
        public Matrix4x4 localToWorldMatrix
        {
            get { return Stub_LocalToWorld ?? Matrix4x4.TRS(position, rotation, Vector3.one); }
        }
        /// <summary>Task 13 follow-up: a stub Transform has no hierarchy, so moving a parent (the
        /// MonitorRig) does not move its child (the camera). A test models that with this seam:
        /// called with (old, new) whenever localPosition is set.</summary>
        public System.Action<Vector3, Vector3> Stub_OnLocalPositionSet;
        Vector3 _localPosition;
        public Vector3 localPosition
        {
            get { return _localPosition; }
            set
            {
                Vector3 old = _localPosition;
                _localPosition = value;
                if (Stub_OnLocalPositionSet != null) Stub_OnLocalPositionSet(old, value);
            }
        }
        public Vector3 localScale { get; set; }

        // `ui tree`'s owner resolution walks THIS to find a plugin's `customUI` ancestor -- real
        // Unity semantics (a plain get/set reference, no hierarchy bookkeeping needed for a stub
        // that only ever WALKS the chain, never renders it).
        public Transform parent { get; set; }

        // P1-6 (c): the CHILD list, for the caption rules that read a control's siblings (a
        // preferences slider's "Text") or its own direct children (a popup's caption). Real Unity:
        // `P Int32 childCount`, `M Transform GetChild(Int32)`, `M Boolean IsChildOf(Transform)`.
        // Kept in step with `parent` by Stub_AddChild; a fixture that only sets `parent` has no
        // children here, which is what an un-staged hierarchy should look like.
        readonly List<Transform> _children = new List<Transform>();
        public void Stub_AddChild(Transform child) { child.parent = this; _children.Add(child); }
        public int childCount { get { return _children.Count; } }
        /// <summary>Real Unity: this transform's index under its parent (0 at the root).</summary>
        public int GetSiblingIndex() { return parent == null ? 0 : parent._children.IndexOf(this); }
        /// <summary>Final review (UI gaps) M3: GetChild calls since the counter was reset, so a
        /// test can prove the sibling-name scan is not quadratic.</summary>
        public static int Stub_GetChildCalls;
        public Transform GetChild(int index) { Stub_GetChildCalls++; return _children[index]; }

        /// <summary>Real Unity: true for itself and for anything below it.</summary>
        public bool IsChildOf(Transform ancestor)
        {
            for (Transform t = this; t != null; t = t.parent)
                if (t == ancestor) return true;
            return false;
        }

        // P4-18: the BASIS. `deltaSpace` rotates a caller's offset out of a local frame, and the
        // whole bug it fixes is a frame confusion -- so the stub models the axes DIRECTLY and
        // executes the real arithmetic rather than returning constants. A stub that handed back
        // world axes for a rotated body could not tell a correct rotation from no rotation at all,
        // which is exactly the failure being fixed.
        //
        // Defaults are the world basis, so an unrotated transform behaves as one.
        Vector3? _right, _up, _forward;

        public Vector3 right
        {
            get { return Stub_Axes != null ? Stub_Axes(0) : _right ?? new Vector3(1f, 0f, 0f); }
            set { _right = value; }
        }

        public Vector3 up
        {
            get { return Stub_Axes != null ? Stub_Axes(1) : _up ?? new Vector3(0f, 1f, 0f); }
            set { _up = value; }
        }

        public Vector3 forward
        {
            get { return Stub_Axes != null ? Stub_Axes(2) : _forward ?? new Vector3(0f, 0f, 1f); }
            set { _forward = value; }
        }

        /// <summary>F5: lets a test ROTATE a body over time (0 = right, 1 = up, 2 = forward), so
        /// settling can be judged on how far a body actually turned rather than on a reported
        /// velocity.</summary>
        public System.Func<int, Vector3> Stub_Axes;

        /// <summary>P6-04: world -> this transform's local frame, with the modelled basis (real
        /// Unity also divides out scale; body frames here are unit-scale).</summary>
        // P6-05: aiming the BORROWED camera. Recorded, so a test can prove the user's camera was
        // never aimed; the basis follows the look direction so the stub stays self-consistent.
        public int Stub_LookAtCalls;

        public void LookAt(Vector3 worldPosition)
        {
            Stub_LookAtCalls++;
            float dx = worldPosition.x - _position.x, dy = worldPosition.y - _position.y,
                  dz = worldPosition.z - _position.z;
            float len = (float)System.Math.Sqrt(dx * dx + dy * dy + dz * dz);
            if (len > 1e-6f) forward = new Vector3(dx / len, dy / len, dz / len);
        }

        public Vector3 InverseTransformPoint(Vector3 world)
        {
            float dx = world.x - _position.x, dy = world.y - _position.y, dz = world.z - _position.z;
            Vector3 r = right, u = up, f = forward;
            return new Vector3(dx * r.x + dy * r.y + dz * r.z,
                               dx * u.x + dy * u.y + dz * u.z,
                               dx * f.x + dy * f.y + dz * f.z);
        }

        /// <summary>P7-07: local point -> world (unit scale): position + TransformDirection.</summary>
        public Vector3 TransformPoint(Vector3 local)
        {
            Vector3 d = TransformDirection(local);
            return new Vector3(_position.x + d.x, _position.y + d.y, _position.z + d.z);
        }

        /// <summary>Unity's own definition: right*x + up*y + forward*z. Real arithmetic.</summary>
        public Vector3 TransformDirection(Vector3 local)
        {
            Vector3 r = right, u = up, f = forward;
            return new Vector3(
                r.x * local.x + u.x * local.y + f.x * local.z,
                r.y * local.x + u.y * local.y + f.y * local.z,
                r.z * local.x + u.z * local.y + f.z * local.z);
        }
    }

    // P7-07: real `UnityEngine.Bounds` (world AABB); only min/max are used.
    public struct Bounds
    {
        public Vector3 min;
        public Vector3 max;
        // G-035: real Bounds' centre/size and its (center, size) constructor.
        public Bounds(Vector3 center, Vector3 size)
        {
            min = center - size * 0.5f;
            max = center + size * 0.5f;
        }
        public Vector3 center { get { return (min + max) * 0.5f; } }
        public Vector3 size { get { return max - min; } }
    }

    // P1-14 (a). Real UnityEngine.CapsuleCollider (`P Single height`, `P Single radius`): the male's
    // AutoColliderGen1Hard..Gen3bHard shaft segments ToySerialController's formula reads.
    public class CapsuleCollider : Collider
    {
        public float height;
        public float radius;
    }

    public class Collider : Component
    {
        // P7-07: the world AABB -- grounding reads the lowest sole surface from it. Optionally
        // MOVES WITH a transform (by its change in y since staging), so a test can model both answers
        // to the open live question: does moving the root drag the posed body, or not?
        Bounds _bounds;
        public Transform Stub_MovesWith;
        public float Stub_MovesWithStartY;
        public Bounds bounds
        {
            get
            {
                if (Stub_MovesWith == null) return _bounds;
                float dy = Stub_MovesWith.position.y - Stub_MovesWithStartY;
                return new Bounds
                {
                    min = new Vector3(_bounds.min.x, _bounds.min.y + dy, _bounds.min.z),
                    max = new Vector3(_bounds.max.x, _bounds.max.y + dy, _bounds.max.z),
                };
            }
            set { _bounds = value; }
        }
        public bool isTrigger;
        public bool enabled = true;

        // `name` is INHERITED from Object now that P3-43 declared it there, exactly as in real
        // Unity. It used to be redeclared here (the engine reports it as `blockedBy`, and a
        // permanently-null name made the blocker report unassertable) -- but a redeclaration HIDES
        // the base member, which is a shape real Unity does not have.
    }

    public struct RaycastHit
    {
        public Collider collider { get; set; }
        public float distance { get; set; }
    }

    public enum QueryTriggerInteraction { Ignore }

    public class Camera : Component
    {
        /// <summary>P4-21: the camera READ reports FOV alongside the pose, because an angle without
        /// its field of view does not reproduce the shot. Defaults to Unity's own 60.</summary>
        public float fieldOfView = 60f;

        /// <summary>G-033 F6 (lead room is a share of the half-WIDTH): real Unity's width / height.
        /// 1 here unless a test sets it.</summary>
        public float aspect { get { return _aspect; } set { _aspect = value; } }
        float _aspect = 1f;

        /// <summary>
        /// Staged viewport point. Real Unity returns z &gt; 0 in front of the camera and x/y in
        /// [0,1] inside the frame; the default here is the ORIGIN, which reads as behind-camera --
        /// so a test that wants an in-frame point must say so explicitly.
        /// </summary>
        public Vector3 Stub_ViewportPoint;

        /// <summary>When set, the viewport point is computed per call (e.g. from where the camera
        /// now stands), so a test can make one placement see the subject and another not.</summary>
        public System.Func<Vector3, Vector3> Stub_ViewportPointFor;

        public Vector3 WorldToViewportPoint(Vector3 position)
        {
            return Stub_ViewportPointFor != null ? Stub_ViewportPointFor(position) : Stub_ViewportPoint;
        }

        // P6-05 (real Unity: Camera : Behaviour). `Render` RECORDS itself: a manual render is the
        // black-skin trap, so the zoom shot must be provably never to call it.
        public bool enabled { get; set; }
        public RenderTexture targetTexture { get; set; }
        public int Stub_RenderCalls;

        public void Render() { Stub_RenderCalls++; }

        // P6-05 live finding: VaM repositions its screenshot camera every frame, so a pose set in
        // a coroutine is gone by render time. Real Unity runs Camera.onPreCull for each camera just
        // before it renders -- after every Update and LateUpdate -- which is where the zoom shot pins
        // its pose. The stub keeps the delegate; Stub_RenderEnabled plays the render step.
        public delegate void CameraCallback(Camera cam);
        public static CameraCallback onPreCull;

        public static void Stub_RenderEnabled(params Camera[] cams)
        {
            for (int i = 0; i < cams.Length; i++)
                if (cams[i] != null && cams[i].enabled && onPreCull != null) onPreCull(cams[i]);
        }
    }

    public static class Physics
    {
        public const int DefaultRaycastLayers = 0;

        // Staged cast results. Static because Unity's Physics is, and the C# tier runs serialised
        // (see tests/csharp/AssemblyInfo.cs) for exactly that reason. Stub_Reset() puts the world
        // back to "nothing in the way" so one test cannot leak a blocker into the next.
        public static bool Stub_SphereCastHits;
        public static Collider Stub_SphereCastCollider;
        public static float Stub_SphereCastDistance;
        public static bool Stub_RaycastHits;
        public static Collider Stub_RaycastCollider;
        public static float Stub_RaycastDistance;
        public static Collider[] Stub_OverlapColliders;
        // G-040: what overlaps a sphere AT this point (null = the staged list above), so a test can
        // tell where the camera was asked to stand from where it ended.
        public static Func<Vector3, Collider[]> Stub_OverlapFor;
        // P7-11: the MULTI-hit casts. Unity's NonAlloc casts return hits in NO particular order, so a
        // test stages them deliberately out of order. Null = fall back to the single staged hit
        // above, so a test written for the one-hit world still describes the same scene.
        public static RaycastHit[] Stub_SphereCastAll;
        public static RaycastHit[] Stub_RaycastAll;
        // P7-14: WHERE the last sphere cast started and which way it went, so a test can pin the
        // spring-arm's direction (focus -> camera) instead of only its verdict.
        // G-040: a RAY's hits by where it starts, which way it goes and how far (null = the staged
        // hits above). The ceiling probe casts straight up from the camera's column; a test stages
        // the ceiling for that ray alone, so a visibility ray never meets it. Unlike the staged hits,
        // a test using this must honour maxDistance, as Unity does.
        public static Func<Vector3, Vector3, float, RaycastHit[]> Stub_RayHitsFor;
        public static Vector3 Stub_LastSphereOrigin;
        public static Vector3 Stub_LastSphereDirection;
        public static float Stub_LastSphereMaxDistance;

        public static void Stub_Reset()
        {
            Stub_SphereCastAll = null;
            Stub_RaycastAll = null;
            Stub_RayHitsFor = null;
            Stub_AllCalls = 0;
            Stub_RaycastCalls = 0;
            Stub_Rays.Clear();
            Stub_LastSphereOrigin = new Vector3();
            Stub_LastSphereDirection = new Vector3();
            Stub_LastSphereMaxDistance = 0f;
            Stub_SphereCastHits = false;
            Stub_SphereCastCollider = null;
            Stub_SphereCastDistance = 0f;
            Stub_RaycastHits = false;
            Stub_RaycastCollider = null;
            Stub_RaycastDistance = 0f;
            Stub_OverlapColliders = null;
            Stub_OverlapFor = null;
        }

        public static bool SphereCast(Vector3 origin, float radius, Vector3 direction,
            out RaycastHit hitInfo, float maxDistance, int layerMask, QueryTriggerInteraction q)
        {
            hitInfo = new RaycastHit();
            if (!Stub_SphereCastHits) return false;
            hitInfo.collider = Stub_SphereCastCollider;
            hitInfo.distance = Stub_SphereCastDistance;
            return true;
        }

        public static bool Raycast(Vector3 origin, Vector3 direction, out RaycastHit hitInfo,
            float maxDistance, int layerMask, QueryTriggerInteraction q)
        {
            hitInfo = new RaycastHit();
            if (!Stub_RaycastHits) return false;
            hitInfo.collider = Stub_RaycastCollider;
            hitInfo.distance = Stub_RaycastDistance;
            return true;
        }

        static int StubHits(RaycastHit[] staged, bool single, Collider col, float dist,
            RaycastHit[] results)
        {
            if (staged == null)
            {
                if (!single || results.Length == 0) return 0;
                var h = new RaycastHit();
                h.collider = col;
                h.distance = dist;
                results[0] = h;
                return 1;
            }
            int n = 0;
            for (int i = 0; i < staged.Length && n < results.Length; i++) results[n++] = staged[i];
            return n;
        }

        public static int SphereCastNonAlloc(Vector3 origin, float radius, Vector3 direction,
            RaycastHit[] results, float maxDistance, int layerMask, QueryTriggerInteraction q)
        {
            Stub_LastSphereOrigin = origin;
            Stub_LastSphereDirection = direction;
            Stub_LastSphereMaxDistance = maxDistance;
            return StubHits(Stub_SphereCastAll, Stub_SphereCastHits, Stub_SphereCastCollider,
                            Stub_SphereCastDistance, results);
        }

        public static int Stub_RaycastCalls;

        // Review of P7-14: the rays ignored origin, direction and length, so the spring-arm's arm ray
        // could be reverted to a camera-origin ray with every test still green. Each ray is recorded.
        public struct Stub_Ray
        {
            public Vector3 Origin;
            public Vector3 Direction;
            public float MaxDistance;
        }

        public static readonly List<Stub_Ray> Stub_Rays = new List<Stub_Ray>();

        static void RecordRay(Vector3 origin, Vector3 direction, float maxDistance)
        {
            var r = new Stub_Ray();
            r.Origin = origin;
            r.Direction = direction;
            r.MaxDistance = maxDistance;
            Stub_Rays.Add(r);
        }

        public static int RaycastNonAlloc(Vector3 origin, Vector3 direction, RaycastHit[] results,
            float maxDistance, int layerMask, QueryTriggerInteraction q)
        {
            Stub_RaycastCalls++;
            RecordRay(origin, direction, maxDistance);
            if (Stub_RayHitsFor != null)
                return StubHits(Stub_RayHitsFor(origin, direction, maxDistance), false, null, 0f, results);
            return StubHits(Stub_RaycastAll, Stub_RaycastHits, Stub_RaycastCollider,
                            Stub_RaycastDistance, results);
        }

        // The ALLOCATING casts return every hit. Real Unity, like the NonAlloc ones, reports a
        // collider the sphere already overlaps at the start of the sweep with distance 0 -- a test
        // stages exactly that to reproduce it; the stub adds no hits of its own.
        static RaycastHit[] StubAll(RaycastHit[] staged, bool single, Collider col, float dist)
        {
            if (staged != null) return (RaycastHit[])staged.Clone();
            var buf = new RaycastHit[1];
            int n = StubHits(null, single, col, dist, buf);
            return n == 0 ? new RaycastHit[0] : buf;
        }

        public static int Stub_AllCalls;

        public static RaycastHit[] SphereCastAll(Vector3 origin, float radius, Vector3 direction,
            float maxDistance, int layerMask, QueryTriggerInteraction q)
        {
            Stub_AllCalls++;
            Stub_LastSphereOrigin = origin;
            Stub_LastSphereDirection = direction;
            Stub_LastSphereMaxDistance = maxDistance;
            return StubAll(Stub_SphereCastAll, Stub_SphereCastHits, Stub_SphereCastCollider,
                           Stub_SphereCastDistance);
        }

        public static RaycastHit[] RaycastAll(Vector3 origin, Vector3 direction, float maxDistance,
            int layerMask, QueryTriggerInteraction q)
        {
            Stub_AllCalls++;
            RecordRay(origin, direction, maxDistance);
            if (Stub_RayHitsFor != null)
                return StubAll(Stub_RayHitsFor(origin, direction, maxDistance), false, null, 0f);
            return StubAll(Stub_RaycastAll, Stub_RaycastHits, Stub_RaycastCollider,
                           Stub_RaycastDistance);
        }

        public static int OverlapSphereNonAlloc(Vector3 position, float radius, Collider[] results,
            int layerMask, QueryTriggerInteraction q)
        {
            Collider[] staged = Stub_OverlapFor != null ? Stub_OverlapFor(position) : Stub_OverlapColliders;
            if (staged == null) return 0;
            int n = 0;
            for (int i = 0; i < staged.Length && n < results.Length; i++)
                results[n++] = staged[i];
            return n;
        }
    }

    public static class Resources
    {
        // Finds INACTIVE objects too, which is exactly why the manifest sweep uses it: a plugin's
        // script object is not activeInHierarchy until its UI panel builds (see P2-16).
        // P3-08. Backed by a real registry rather than always empty. Returning `new T[0]`
        // unconditionally made EVERY code path that scans the object graph unreachable offline --
        // the session-scope plugin manager and the stalled-plugin sweep among them -- so those
        // could only ever be tested by their "found nothing" branch, which is the branch that
        // proves least. Static, and cleared per VamWorld like the atom registry.
        public static readonly List<object> Stub_Objects = new List<object>();

        // Fix round 1 (Task 3 review): PROVES a hoist actually happened rather than just asserting
        // it -- a per-TYPE call count, so a test can assert "the MVRPluginManager sweep ran once per
        // `ui tree` call, not once per row" instead of trusting that the refactor did what its
        // comment claims. Reset per VamWorld alongside Stub_Objects itself (TestBridge.cs).
        public static readonly Dictionary<Type, int> Stub_FindCallCounts = new Dictionary<Type, int>();

        public static T[] FindObjectsOfTypeAll<T>()
        {
            Type t = typeof(T);
            int n;
            Stub_FindCallCounts.TryGetValue(t, out n);
            Stub_FindCallCounts[t] = n + 1;

            var hits = new List<T>();
            foreach (object o in Stub_Objects)
                if (o is T) hits.Add((T)o);
            return hits.ToArray();
        }

        public static int Stub_FindCallCount<T>()
        {
            int n;
            return Stub_FindCallCounts.TryGetValue(typeof(T), out n) ? n : 0;
        }
    }
}

// `ui tree`'s widget family, half A: Unity's OWN UI components (Button/Toggle/Slider/InputField),
// which VaM's UIDynamic* wrappers (declared in the global namespace below, alongside Atom and
// JSONStorable) hold a reference to. Third-party, like the rest of UnityEngine.* in this file --
// out of stub_freshness's VAM_TYPES scope, same as Object/GameObject/Transform above -- but the
// CLICK semantics still have to be faithful, because they are executed by the unit tier, not merely
// type-checked.
namespace UnityEngine.XR
{
    // Perf request G (spec 2026-11-20 vr-status, perf-review ruling 1): Unity's own XR state, read
    // once a second on the main thread for the heartbeat's `xr` block. The real types live in VaM's
    // UnityEngine.VRModule (2018.1); build_plugin --check compiles against them.
    public enum UserPresenceState { Unsupported = -1, NotPresent = 0, Present = 1, Unknown = 2 }

    public static class XRSettings
    {
        public static bool Stub_Enabled;
        public static string Stub_LoadedDeviceName = "";
        public static bool Stub_IsDeviceActive;
        public static int Stub_EyeTextureWidth;
        public static int Stub_EyeTextureHeight;
        public static float Stub_EyeTextureResolutionScale = 1f;
        /// <summary>A member name whose read throws (as a missing XR runtime can).</summary>
        public static string Stub_ThrowOn = "";

        public static void Stub_Reset()
        {
            Stub_Enabled = false;
            Stub_LoadedDeviceName = "";
            Stub_IsDeviceActive = false;
            Stub_EyeTextureWidth = Stub_EyeTextureHeight = 0;
            Stub_EyeTextureResolutionScale = 1f;
            Stub_ThrowOn = "";
            XRDevice.Stub_Reset();
        }

        internal static void Stub_Check(string member)
        {
            if (Stub_ThrowOn == member) throw new System.InvalidOperationException("staged XR failure");
        }

        public static bool enabled { get { Stub_Check("enabled"); return Stub_Enabled; } }
        public static string loadedDeviceName { get { Stub_Check("loadedDeviceName"); return Stub_LoadedDeviceName; } }
        public static bool isDeviceActive { get { Stub_Check("isDeviceActive"); return Stub_IsDeviceActive; } }
        public static int eyeTextureWidth { get { Stub_Check("eyeTextureWidth"); return Stub_EyeTextureWidth; } }
        public static int eyeTextureHeight { get { Stub_Check("eyeTextureHeight"); return Stub_EyeTextureHeight; } }
        public static float eyeTextureResolutionScale
        {
            get { Stub_Check("eyeTextureResolutionScale"); return Stub_EyeTextureResolutionScale; }
        }
    }

    public static class XRDevice
    {
        public static bool Stub_IsPresent;
        public static string Stub_Model = "";
        public static float Stub_RefreshRate;
        public static UserPresenceState Stub_UserPresence = UserPresenceState.Unsupported;

        public static void Stub_Reset()
        {
            Stub_IsPresent = false;
            Stub_Model = "";
            Stub_RefreshRate = 0f;
            Stub_UserPresence = UserPresenceState.Unsupported;
        }

        public static bool isPresent { get { XRSettings.Stub_Check("isPresent"); return Stub_IsPresent; } }
        public static string model { get { XRSettings.Stub_Check("model"); return Stub_Model; } }
        public static float refreshRate { get { XRSettings.Stub_Check("refreshRate"); return Stub_RefreshRate; } }
        public static UserPresenceState userPresence
        {
            get { XRSettings.Stub_Check("userPresence"); return Stub_UserPresence; }
        }
    }
}

// G-033 F7. Verified real (probe_api.ps1 -Type DepthOfField): UnityStandardAssets.ImageEffects.
// DepthOfField : PostEffectsBase, in Assembly-CSharp, with public FIELDS focalLength, aperture and
// focalTransform (a set focalTransform overrides focalLength). Only those three are modelled.
namespace UnityStandardAssets.ImageEffects
{
    public class PostEffectsBase : UnityEngine.MonoBehaviour
    {
    }

    public class DepthOfField : PostEffectsBase
    {
        public float focalLength;
        public float aperture;
        public UnityEngine.Transform focalTransform;
    }
}

namespace UnityEngine.Profiling
{
    /// <summary>Spec 2026-11-20 (perf request 1): Unity's own heap figures, read once a second on
    /// the main thread for the heartbeat. Members are checked against VaM's real
    /// UnityEngine.CoreModule by stub_freshness.</summary>
    public static class Profiler
    {
        public static long Stub_MonoUsed;
        public static long Stub_MonoHeap;
        public static long Stub_Allocated;
        public static long Stub_Reserved;

        public static void Stub_Reset()
        {
            Stub_MonoUsed = Stub_MonoHeap = Stub_Allocated = Stub_Reserved = 0L;
        }

        public static long GetMonoUsedSizeLong() { return Stub_MonoUsed; }
        public static long GetMonoHeapSizeLong() { return Stub_MonoHeap; }
        public static long GetTotalAllocatedMemoryLong() { return Stub_Allocated; }
        public static long GetTotalReservedMemoryLong() { return Stub_Reserved; }
    }
}

namespace UnityEngine.UI
{
    // G-015: both are MonoBehaviours in real Unity (Text : MaskableGraphic, Button : Selectable, all
    // UIBehaviour : MonoBehaviour), so they carry a GameObject, a Transform and an instance id. They
    // were plain classes here because nothing scanned them; `ui tree` now lists VaM's own plain
    // Buttons (captioned by a child Text), which needs exactly those members.
    // P1-6 (c): real Text : MaskableGraphic : Graphic. Graphic is what InputField.placeholder is
    // typed as (`P Graphic placeholder`), so it exists here only to carry that type honestly.
    public class Graphic : UnityEngine.MonoBehaviour { }

    /// <summary>G-024: real UnityEngine.UI.ScrollRect (probe_api 2026-11-15): `P RectTransform
    /// content`, `P RectTransform viewport`, `P Boolean vertical`, `P Single
    /// verticalNormalizedPosition` (1 = top, 0 = bottom). The stub keeps what is set; a test can
    /// make the setter clamp or ignore a value, as Unity's elastic/clamped movement can.</summary>
    public class ScrollRect : UnityEngine.MonoBehaviour
    {
        public UnityEngine.RectTransform content { get; set; }
        public UnityEngine.RectTransform viewport { get; set; }
        bool _vertical = true;
        public bool vertical { get { return _vertical; } set { _vertical = value; } }
        float _pos = 1f;
        public bool Stub_IgnoreSet;
        public int Stub_SetCount;
        /// <summary>(current, requested) -> what the view keeps: models Unity's setter, which skips a
        /// move of 0.01 local units or less.</summary>
        public System.Func<float, float, float> Stub_OnSet;
        public float verticalNormalizedPosition
        {
            get { return _pos; }
            set
            {
                Stub_SetCount++;
                if (Stub_IgnoreSet) return;
                _pos = Stub_OnSet == null ? value : Stub_OnSet(_pos, value);
            }
        }
    }

    public class Text : Graphic
    {
        public string text;
    }

    public class Button : UnityEngine.MonoBehaviour
    {
        public bool interactable = true;
        public ButtonClickedEvent onClick = new ButtonClickedEvent();

        // P8-10 review I4/M1. Unity's Button.Press checks IsActive() && IsInteractable() (IL):
        // IsActive (UIBehaviour) is false when the component or its GameObject is disabled -- an
        // atom that is off; IsInteractable (Selectable) also honours a CanvasGroup that disallows
        // interaction. Modelled so a refusal test can tell "refused" from "never reachable".
        public bool Stub_Active = true;
        public bool Stub_GroupsAllowInteraction = true;
        public bool IsActive() { return Stub_Active; }
        public bool IsInteractable() { return interactable && Stub_GroupsAllowInteraction; }

        public class ButtonClickedEvent
        {
            public int Stub_InvokeCount;
            public System.Action Stub_Handler;

            // CRITICAL: Unity fires onClick regardless of `interactable` -- that check lives in the
            // EVENT SYSTEM (it never raises the pointer event on a non-interactable control), not on
            // the event itself. A stub that declined to Invoke() here would be KINDER than reality
            // and would leave a later task's "a disabled button's click is refused" test unable to
            // fail: the click would never reach the handler either way, so a bug that let a refused
            // click through anyway could never be told apart from a correct refusal.
            public void Invoke()
            {
                Stub_InvokeCount++;
                if (Stub_Handler != null) Stub_Handler();
            }
        }
    }

    // FINAL REVIEW I1: `interactable` on Toggle and Slider. Real `UnityEngine.UI.Toggle` and
    // `Slider` both derive from `Selectable`, which declares `P Boolean interactable` -- verified
    // with `probe_api.ps1 -Type UnityEngine.UI.Selectable -Filter interactable -Asm UnityEngine.UI`.
    // Declared directly here rather than by adding a Selectable base, matching how Button already
    // models it (Button derives from Selectable in reality too). `stub_freshness` puts UnityEngine
    // out of scope by design, so it did NOT catch the omission and will not catch a future one --
    // which is why the probe output is recorded here in the source.
    // P1-6 (a): a Component, as in Unity (Selectable -> UIBehaviour -> MonoBehaviour), so a plain
    // Toggle can sit in the scene graph, carry a caption child and be found by the UI scan.
    public class Toggle : UnityEngine.MonoBehaviour
    {
        public bool isOn;
        public bool interactable = true;
        public ToggleEvent onValueChanged = new ToggleEvent();

        public class ToggleEvent
        {
            public System.Action<bool> Stub_Handler;
            public void Invoke(bool value) { if (Stub_Handler != null) Stub_Handler(value); }
        }
    }

    // P1-6 (c): Components, as in Unity (Selectable -> UIBehaviour -> MonoBehaviour), so VaM's own
    // plain preference sliders and text fields can sit in the scene graph and be found by the scan.
    public class Slider : UnityEngine.MonoBehaviour
    {
        // Real Unity's `value` setter fires onValueChanged when the value changes -- that event is
        // how VaM's preference code hears a slider move, so the stub models it rather than a field.
        float _value;
        public float value
        {
            get { return _value; }
            set
            {
                // Real Unity (Slider.Set) clamps to minValue..maxValue and rounds when
                // wholeNumbers BEFORE comparing and firing. Opt-in here: the default maxValue (1)
                // would clamp every slider older tests drive without staging a range.
                if (Stub_ClampLikeUnity)
                {
                    if (value < minValue) value = minValue;
                    if (value > maxValue) value = maxValue;
                    if (wholeNumbers) value = (float)System.Math.Round(value);
                }
                bool changed = value != _value;
                _value = value;
                if (changed) onValueChanged.Invoke(value);
            }
        }
        public float minValue;
        public float maxValue = 1f;
        public bool wholeNumbers;
        public bool Stub_ClampLikeUnity;
        public bool interactable = true;   // see the Toggle comment above (FINAL REVIEW I1)
        public SliderEvent onValueChanged = new SliderEvent();

        public class SliderEvent
        {
            public System.Action<float> Stub_Handler;
            public void Invoke(float v) { if (Stub_Handler != null) Stub_Handler(v); }
        }
    }

    public class InputField : UnityEngine.MonoBehaviour
    {
        // The `text` setter does NOT fire onEndEdit in real Unity (only typing + Enter / focus loss
        // does). VaM's preference code listens on onEndEdit (UserPreferences.InitUI IL:
        // `creatorNameInputField.get_onEndEdit` -> set_creatorName), so a write that only assigns
        // `text` never reaches VaM -- the stub keeps that distinction visible.
        // G-023: real Unity truncates an assigned `text` to `characterLimit` (0 = no limit), so a
        // write is not guaranteed to read back as written -- the stub keeps that visible too.
        public int characterLimit;
        string _text;
        public string text
        {
            get { return _text; }
            set
            {
                _text = value != null && characterLimit > 0 && value.Length > characterLimit
                    ? value.Substring(0, characterLimit)
                    : value;
            }
        }
        public bool interactable = true;
        public bool readOnly;
        public Graphic placeholder;
        public SubmitEvent onEndEdit = new SubmitEvent();

        public class SubmitEvent
        {
            public System.Action<string> Stub_Handler;
            public void Invoke(string value) { if (Stub_Handler != null) Stub_Handler(value); }
        }
    }
}

namespace BepInEx
{
    // Real BepInEx 5 (BepInEx.xml): GUID/Name are strings, Version a System.Version.
    [AttributeUsage(AttributeTargets.Class)]
    public class BepInPlugin : Attribute
    {
        public BepInPlugin(string guid, string name, string version)
        {
            GUID = guid; Name = name; Version = new Version(version);
        }
        public string GUID { get; private set; }
        public string Name { get; private set; }
        public Version Version { get; private set; }
    }

    // Real: `Metadata`, `Instance`, `Location` (getters; BepInEx sets them while loading). Settable
    // here so a test can stage the plugins BepInEx would have loaded.
    public class PluginInfo
    {
        public BepInPlugin Metadata { get; set; }
        public BaseUnityPlugin Instance { get; set; }
        public string Location { get; set; }
    }

    public class BaseUnityPlugin : UnityEngine.MonoBehaviour
    {
        public PluginInfo Info { get; set; }

        readonly BepInEx.Logging.ManualLogSource _log = new BepInEx.Logging.ManualLogSource();
        readonly BepInEx.Configuration.ConfigFile _config = new BepInEx.Configuration.ConfigFile();

        // A real one, not null, so the unit tier can run the plugin's own Awake (its order of
        // steps is behaviour: the update channel's loaded marker comes before `enabled`).
        public BepInEx.Configuration.ConfigFile Config { get { return _config; } }

        // A real sink, not null: the plugin logs on several failure paths the unit tier exercises,
        // and a null Logger would turn each of those into an NRE that masks the behaviour under test.
        public BepInEx.Logging.ManualLogSource Logger { get { return _log; } }
    }
}

namespace BepInEx.Bootstrap
{
    // Real: `static Dictionary<string, PluginInfo> PluginInfos`, keyed by GUID, filled while
    // BepInEx loads plugins. Tests stage it and clear it (VamWorld does, per world).
    public static class Chainloader
    {
        public static readonly System.Collections.Generic.Dictionary<string, BepInEx.PluginInfo>
            PluginInfos = new System.Collections.Generic.Dictionary<string, BepInEx.PluginInfo>();
    }
}

namespace BepInEx.Configuration
{
    /// <summary>
    /// Stores its value, like the real BepInEx entry. It previously discarded writes and always
    /// read back default(T), which meant the unit tier could not stage a configured token at all --
    /// so the config-fallback branch of P1-07's token choice was untestable.
    /// </summary>
    public abstract class ConfigEntryBase { }

    public abstract class AcceptableValueBase { }

    //: The real one (BepInEx 5, probed 2026-12-04): AcceptableValueList`1 : AcceptableValueBase,
    //: P T[] AcceptableValues, Clamp/IsValid. Configuration Manager draws it as a choice of buttons.
    public class AcceptableValueList<T> : AcceptableValueBase where T : System.IEquatable<T>
    {
        public AcceptableValueList(params T[] acceptableValues) { AcceptableValues = acceptableValues; }
        public virtual T[] AcceptableValues { get; private set; }
    }

    //: The real one's shape: text, an optional range, and free-form tags (Configuration Manager
    //: reads its ConfigurationManagerAttributes from the tags).
    public class ConfigDescription
    {
        public ConfigDescription(string description, AcceptableValueBase acceptableValues = null,
            params object[] tags)
        {
            Description = description;
            AcceptableValues = acceptableValues;
            Tags = tags ?? new object[0];
        }

        public string Description { get; private set; }
        public AcceptableValueBase AcceptableValues { get; private set; }
        public object[] Tags { get; private set; }
    }

    public class ConfigEntry<T> : ConfigEntryBase
    {
        public ConfigEntry() { }

        public ConfigEntry(T value) { Value = value; }

        public T Value { get; set; }
    }

    public class ConfigFile
    {
        /// <summary>Test seam: a value for "section.key" that Bind returns instead of the default,
        /// as if the user had set it in the .cfg.</summary>
        public readonly System.Collections.Generic.Dictionary<string, object> Stub_Values =
            new System.Collections.Generic.Dictionary<string, object>();

        /// <summary>Test seam: what each "section.key" was bound with.</summary>
        public readonly System.Collections.Generic.Dictionary<string, ConfigDescription> Stub_Descriptions =
            new System.Collections.Generic.Dictionary<string, ConfigDescription>();

        public ConfigEntry<T> Bind<T>(string section, string key, T defaultValue, string description)
        {
            return Bind(section, key, defaultValue, new ConfigDescription(description));
        }

        public ConfigEntry<T> Bind<T>(string section, string key, T defaultValue, ConfigDescription configDescription = null)
        {
            Stub_Descriptions[section + "." + key] = configDescription;
            object set;
            if (Stub_Values.TryGetValue(section + "." + key, out set)) return new ConfigEntry<T>((T)set);
            return new ConfigEntry<T>(defaultValue);
        }
    }
}

namespace BepInEx.Logging
{
    public class ManualLogSource
    {
        // Recorded so a test can assert that a swallowed-looking failure (a monitor-UI restore that
        // did not take, a reclaimed capture lane) is actually reported somewhere.
        public readonly List<string> Stub_Messages = new List<string>();

        public void LogInfo(object data) { Stub_Messages.Add("INFO " + data); }
        public void LogWarning(object data) { Stub_Messages.Add("WARN " + data); }
        public void LogError(object data) { Stub_Messages.Add("ERROR " + data); }
    }
}

// A WORKING minimal SimpleJSON, not a shape-only stub.
//
// The compile tier only needed signatures, but the C# unit tier EXECUTES the plugin, and a JSON
// library that stores nothing makes every assertion meaningless (which is exactly what happened on
// the first run: 30 tests failed because `content["w"].AsInt = ow` wrote into the void).
//
// Two semantics are load-bearing and reproduced deliberately:
//   * SCALARS ARE STRINGS. VaM's SimpleJSON serializes bool/int/float as QUOTED strings, so
//     AsBool's setter stores "true"/"false". This is the trap the hub guards with `_is_true`, and a
//     fake that stored real booleans would hide every instance of it.
//   * LAZY CREATION. `node["missing"]` returns a creator bound to (parent, key) rather than null,
//     and assigning through it inserts into the parent. Without that, the plugin's entire
//     `content["w"].AsInt = ow` idiom silently drops every field.
//
// FIDELITY CAVEAT, stated plainly: this is written from the plugin's usage, not decompiled from
// VaM's actual SimpleJSON, and it cannot be executed against the real one (Assembly-CSharp is
// Unity-native-backed and cannot be loaded outside VaM). The live tier is what confirms the real
// library agrees; treat a unit-tier-only result about JSON edge semantics as provisional.
namespace SimpleJSON
{
    public class JSONNode
    {
        protected string _value = "";

        public virtual JSONNode this[string key]
        {
            get { return new JSONLazyCreator(this, key); }
            set { }
        }

        public virtual JSONNode this[int index]
        {
            get { return new JSONLazyCreator(this); }
            set { }
        }

        public virtual string Value { get { return _value; } set { _value = value; } }

        //: FAITHFUL TO THE REAL IL, not to what would be safe (P3-40). Dumped from
        //: `SimpleJSON.JSONNode::get_AsBool` on 2026-07-30:
        //:     Boolean.TryParse(Value, out b) ? b : !String.IsNullOrEmpty(Value)
        //: So it is correct for "true"/"false"/"True" and returns TRUE for EVERY other non-empty
        //: string -- "0" and "no" included.
        //:
        //: This stub used to implement the SAFE version (`v == "true" || v == "1"`), which meant no
        //: test could ever catch a raw `.AsBool` on a wire argument: the stub was kinder than
        //: reality and hid five real bugs. A stub that models the call but not its semantics is the
        //: recurring defect here; this one now models the semantics, warts included.
        public virtual bool AsBool
        {
            get
            {
                bool parsed;
                if (bool.TryParse(Value, out parsed)) return parsed;
                return !string.IsNullOrEmpty(Value);
            }
            set { Value = value ? "true" : "false"; }
        }

        public virtual int AsInt
        {
            get
            {
                int i;
                return int.TryParse(Value, System.Globalization.NumberStyles.Any,
                                    System.Globalization.CultureInfo.InvariantCulture, out i) ? i : 0;
            }
            set { Value = value.ToString(System.Globalization.CultureInfo.InvariantCulture); }
        }

        public virtual float AsFloat
        {
            get
            {
                float f;
                return float.TryParse(Value, System.Globalization.NumberStyles.Any,
                                      System.Globalization.CultureInfo.InvariantCulture, out f) ? f : 0f;
            }
            set { Value = value.ToString(System.Globalization.CultureInfo.InvariantCulture); }
        }

        public virtual void Add(JSONNode item) { }
        public virtual void Add(string key, JSONNode item) { }
        public virtual int Count { get { return 0; } }

        /// <summary>P3-36. Real SimpleJSON hands back an EMPTY array rather than null for a node
        /// that is not one, which is what lets `foreach (JSONNode a in jc["atoms"].AsArray)` be
        /// written without a null check. Modelled the same way so the checkpoint path behaves
        /// identically offline -- returning null here would make the stub tier disagree with VaM
        /// about a case the code relies on.</summary>
        public virtual JSONArray AsArray { get { return new JSONArray(); } }

        // Escaped as VaM's SimpleJSON escapes (backslash, quote, \n \r \t \b \f). The stub once wrote
        // strings raw, so any value holding a quote (a plugin manifest, a JSON result) came back cut
        // short after a write-and-parse -- the wire fixtures found it.
        public virtual string ToString(string prefix) { return "\"" + Escape(Value) + "\""; }

        public static string Escape(string text)
        {
            if (text == null) return "";
            var sb = new System.Text.StringBuilder(text.Length + 8);
            foreach (char c in text)
            {
                switch (c)
                {
                    case '\\': sb.Append("\\\\"); break;
                    case '"': sb.Append("\\\""); break;
                    case '\n': sb.Append("\\n"); break;
                    case '\r': sb.Append("\\r"); break;
                    case '\t': sb.Append("\\t"); break;
                    case '\b': sb.Append("\\b"); break;
                    case '\f': sb.Append("\\f"); break;
                    default: sb.Append(c); break;
                }
            }
            return sb.ToString();
        }
        public override string ToString() { return ToString(""); }

        /// <summary>P3-36. The overload VaM's own SaveJSONInternal uses, and the ONLY one the
        /// checkpoint path may call: the no-arg ToString() is a separate virtual overload that
        /// NREs on some real nodes. Modelled here so the unit tier exercises the same call.</summary>
        public virtual void ToString(string prefix, System.Text.StringBuilder sb)
        {
            if (Stub_ToStringThrows) throw new System.NullReferenceException("stub: unserializable node");
            sb.Append(ToString(prefix));
        }

        /// <summary>Set to model the real failure: a storable whose tree contains a null node, which
        /// makes SimpleJSON's serializer throw. Without this the checkpoint's drop-and-report
        /// fallback is unreachable offline -- and an unreachable fallback is an untested one.</summary>
        public bool Stub_ToStringThrows;

        // SimpleJSON's implicit conversions -- assigning a raw string to a node is idiomatic
        // (node["k"] = "v") and the plugin relies on it throughout.
        public static implicit operator JSONNode(string s) { return new JSONData(s); }
        public static implicit operator string(JSONNode d) { return d == null ? null : d.Value; }
    }

    public class JSONClass : JSONNode
    {
        readonly Dictionary<string, JSONNode> _dict = new Dictionary<string, JSONNode>();

        public override JSONNode this[string key]
        {
            get
            {
                JSONNode n;
                if (_dict.TryGetValue(key, out n)) return n;
                return new JSONLazyCreator(this, key);
            }
            set { _dict[key] = value; }
        }

        public override void Add(string key, JSONNode item) { _dict[key] = item; }
        public override int Count { get { return _dict.Count; } }
        public bool Has(string key) { return _dict.ContainsKey(key); }
        // Real SimpleJSON (probe): `P IEnumerable<String> Keys`, `M Boolean HasKey(String)`.
        public IEnumerable<string> Keys { get { return new List<string>(_dict.Keys); } }
        public bool HasKey(string key) { return _dict.ContainsKey(key); }
        // Task 12. Real (probe): `M JSONNode Remove(String)` -- the removed node, or null.
        public JSONNode Remove(string key)
        {
            JSONNode n;
            if (!_dict.TryGetValue(key, out n)) return null;
            _dict.Remove(key);
            return n;
        }
        // Task 12. Real (probe): `M IEnumerator GetEnumerator()` on JSONClass, the NON-generic
        // form, which yields KeyValuePair<String, JSONNode> -- how a plugin walks an object's keys
        // without `.Keys` (the in-game Mono compiler's KeyCollection landmine).
        public System.Collections.IEnumerator GetEnumerator()
        {
            foreach (KeyValuePair<string, JSONNode> kv in _dict) yield return kv;
        }

        public override string ToString(string prefix)
        {
            var sb = new System.Text.StringBuilder("{");
            bool first = true;
            foreach (var kv in _dict)
            {
                if (!first) sb.Append(",");
                first = false;
                sb.Append("\"").Append(kv.Key).Append("\":").Append(kv.Value.ToString(prefix));
            }
            return sb.Append("}").ToString();
        }

        // Recurses through children so a single throwing storable propagates, exactly as the real
        // serializer does -- otherwise the fallback would never see a failure to recover from.
        public override void ToString(string prefix, System.Text.StringBuilder sb)
        {
            if (Stub_ToStringThrows) throw new System.NullReferenceException("stub: unserializable node");
            sb.Append("{");
            bool first = true;
            foreach (var kv in _dict)
            {
                if (!first) sb.Append(",");
                first = false;
                sb.Append("\"").Append(kv.Key).Append("\":");
                kv.Value.ToString(prefix, sb);
            }
            sb.Append("}");
        }
    }

    public class JSONArray : JSONNode
    {
        readonly List<JSONNode> _list = new List<JSONNode>();

        public override JSONNode this[int index]
        {
            get { return index >= 0 && index < _list.Count ? _list[index] : new JSONLazyCreator(this); }
            set { if (index >= 0 && index < _list.Count) _list[index] = value; else _list.Add(value); }
        }

        public override void Add(JSONNode item) { _list.Add(item); }
        public override void Add(string key, JSONNode item) { _list.Add(item); }
        public override int Count { get { return _list.Count; } }
        public override JSONArray AsArray { get { return this; } }

        // So `foreach (JSONNode n in arr.AsArray)` enumerates the real contents.
        public System.Collections.Generic.IEnumerator<JSONNode> GetEnumerator()
        {
            return _list.GetEnumerator();
        }

        public override string ToString(string prefix)
        {
            var sb = new System.Text.StringBuilder("[");
            for (int i = 0; i < _list.Count; i++)
            {
                if (i > 0) sb.Append(",");
                sb.Append(_list[i].ToString(prefix));
            }
            return sb.Append("]").ToString();
        }

        public override void ToString(string prefix, System.Text.StringBuilder sb)
        {
            if (Stub_ToStringThrows) throw new System.NullReferenceException("stub: unserializable node");
            sb.Append("[");
            for (int i = 0; i < _list.Count; i++)
            {
                if (i > 0) sb.Append(",");
                _list[i].ToString(prefix, sb);
            }
            sb.Append("]");
        }
    }

    public class JSONData : JSONNode
    {
        public JSONData(string value) { _value = value; }
        public JSONData(bool value) { AsBool = value; }
        public JSONData(float value) { AsFloat = value; }
        public JSONData(int value) { AsInt = value; }
    }

    /// <summary>Returned for a missing key; assigning through it inserts into the parent.</summary>
    public class JSONLazyCreator : JSONNode
    {
        readonly JSONNode _parent;
        readonly string _key;

        public JSONLazyCreator(JSONNode parent) { _parent = parent; }
        public JSONLazyCreator(JSONNode parent, string key) { _parent = parent; _key = key; }

        void Commit(JSONNode node)
        {
            if (_key != null) _parent.Add(_key, node);
            else _parent.Add(node);
        }

        // Reading a missing key yields "", which is what the plugin's
        // `args["x"] != null && args["x"].Value != ""` presence checks rely on.
        public override string Value { get { return ""; } set { Commit(new JSONData(value)); } }
        public override bool AsBool { get { return false; } set { Commit(new JSONData(value)); } }
        public override int AsInt { get { return 0; } set { Commit(new JSONData(value)); } }
        public override float AsFloat { get { return 0f; } set { Commit(new JSONData(value)); } }

        public override JSONNode this[string key]
        {
            get { return new JSONLazyCreator(Materialize(), key); }
            set { Materialize()[key] = value; }
        }

        JSONNode Materialize()
        {
            var c = new JSONClass();
            Commit(c);
            return c;
        }

        public override string ToString(string prefix) { return "null"; }
    }

    public static class JSON
    {
        /// <summary>
        /// Enough of a parser for the plugin's request path: objects, arrays, strings, and bare
        /// scalars (kept as strings, matching how VaM hands everything over).
        /// </summary>
        public static JSONNode Parse(string json)
        {
            if (string.IsNullOrEmpty(json)) return null;
            int i = 0;
            try { return ParseValue(json, ref i); }
            catch (Exception) { return null; }
        }

        static void SkipWs(string s, ref int i)
        {
            while (i < s.Length && char.IsWhiteSpace(s[i])) i++;
        }

        static JSONNode ParseValue(string s, ref int i)
        {
            SkipWs(s, ref i);
            if (i >= s.Length) return null;
            char c = s[i];
            if (c == '{') return ParseObject(s, ref i);
            if (c == '[') return ParseArray(s, ref i);
            if (c == '"') return new JSONData(ParseString(s, ref i));
            int start = i;
            while (i < s.Length && ",}] \t\r\n".IndexOf(s[i]) < 0) i++;
            return new JSONData(s.Substring(start, i - start));
        }

        static JSONNode ParseObject(string s, ref int i)
        {
            var o = new JSONClass();
            i++; // {
            SkipWs(s, ref i);
            if (i < s.Length && s[i] == '}') { i++; return o; }
            while (i < s.Length)
            {
                SkipWs(s, ref i);
                string key = ParseString(s, ref i);
                SkipWs(s, ref i);
                if (i < s.Length && s[i] == ':') i++;
                o[key] = ParseValue(s, ref i);
                SkipWs(s, ref i);
                if (i < s.Length && s[i] == ',') { i++; continue; }
                if (i < s.Length && s[i] == '}') { i++; break; }
                break;
            }
            return o;
        }

        static JSONNode ParseArray(string s, ref int i)
        {
            var a = new JSONArray();
            i++; // [
            SkipWs(s, ref i);
            if (i < s.Length && s[i] == ']') { i++; return a; }
            while (i < s.Length)
            {
                a.Add(ParseValue(s, ref i));
                SkipWs(s, ref i);
                if (i < s.Length && s[i] == ',') { i++; continue; }
                if (i < s.Length && s[i] == ']') { i++; break; }
                break;
            }
            return a;
        }

        static string ParseString(string s, ref int i)
        {
            SkipWs(s, ref i);
            if (i >= s.Length || s[i] != '"') return "";
            i++;
            var sb = new System.Text.StringBuilder();
            while (i < s.Length && s[i] != '"')
            {
                if (s[i] == '\\' && i + 1 < s.Length)
                {
                    i++;
                    char e = s[i];
                    if (e == 'n') sb.Append('\n');
                    else if (e == 't') sb.Append('\t');
                    else if (e == 'r') sb.Append('\r');
                    else if (e == 'b') sb.Append('\b');
                    else if (e == 'f') sb.Append('\f');
                    else sb.Append(e);
                }
                else sb.Append(s[i]);
                i++;
            }
            i++; // closing quote
            return sb.ToString();
        }
    }
}

// --- VaM (Assembly-CSharp) global-namespace types ------------------------------------------------

/// <summary>
/// The base every named storable param derives from. Split out because `name` is declared HERE in
/// the real assemblies, not on JSONStorableFloat -- the freshness gate caught the stub claiming it
/// on the subclass, which would have been a phantom member. Mirroring VaM's real hierarchy keeps
/// the inherited access (`jsonFloat.name`) honest instead of suppressing the check.
/// </summary>
public class JSONStorableParam
{
    /// <summary>The name set_param resolves against. Reported by find_morphs so a returned morph
    /// round-trips, rather than being guessed from the display name.</summary>
    public string name;
    /// <summary>G-037: VaM's ResyncMorphRegistry sets a morph control's name to "morph: X" and its
    /// altName to the bare display name X (IL), which is how set_param finds the morph it set.</summary>
    public string altName;
}

// P2-23: A PARAM THAT ALWAYS STORES EXACTLY WHAT IT WAS GIVEN CANNOT EXERCISE A READ-BACK CHECK.
// Real VaM params do two things these stubs did not model: a JSONStorableFloat CLAMPS to its range
// when `constrained`, and some params silently IGNORE a write (a value outside a chooser's list, a
// url VaM normalises or refuses, a param backed by something read-only). With a stub that stored
// faithfully, a set_param test could not tell "verified" from "unverifiable" -- so every test of the
// read-back would have passed for the wrong reason.
//
// `Stub_Transform` is a single SEAM covering both, and deliberately makes no claim about the real
// type's member list (`Stub_` members are exempt from stub_freshness for exactly that reason):
// return the incoming value to store it, the OLD value to ignore the write, or anything else to
// model a clamp or a normalisation.
public class JSONStorableFloat : JSONStorableParam
{
    public System.Func<float, float, float> Stub_Transform;   // (incoming, current) -> stored

    /// <summary>P4-22: a value that is a FUNCTION OF TIME. The temporal sampler exists because a
    /// physics value MOVES, so a stub that could only hold a constant could not test it at all --
    /// every window would report range 0 and every interpretation would read "settled".</summary>
    public System.Func<float> Stub_Read;

    public float val
    {
        get { return Stub_Read != null ? Stub_Read() : _val; }
        set
        {
            // P1-14 (b): VaM's own setter clamps a CONSTRAINED float to [min, max] (verified real:
            // P constrained, P min, P max) -- the motion driver counts clamps by read-back.
            if (constrained) value = value < min ? min : (value > max ? max : value);
            _val = Stub_Transform == null ? value : Stub_Transform(value, _val);
            // G-037 item 1, from the real IL (InternalSetVal): an UNCONSTRAINED float takes the
            // value and then GROWS its range to fit it (min = val when min > val, max = val when
            // max < val). That is the "silent widening" set_param now reports. (The real setter
            // also consults the UI slider's own limits; no slider exists in the unit tier.)
            if (!constrained)
            {
                if (min > _val) min = _val;
                if (max < _val) max = _val;
            }
        }
    }

    float _val;
    public float min { get; set; }
    public float max { get; set; }
    public bool constrained { get; set; }
}

public class JSONStorableBool
{
    /// <summary>
    /// The catalog item this bool controls, when it is one of VaM's "clothing:"/"hair:" toggles.
    /// Flipping the bool is how an item is worn, so the item's own `active` state MUST follow --
    /// modelling them as independent made the wear path untestable and would have let a test pass
    /// on a toggle that activated nothing.
    /// </summary>
    public DAZDynamicItem Stub_Item;

    // The coupling runs BOTH ways. Writing the toggle wears the item; and when something else
    // changes the item -- RemoveAllClothing flips it without going through any toggle -- the
    // toggle must report the new state, because in VaM it is a view onto the item rather than a
    // second copy of the answer. A getter that returned its own remembered `_val` would have let
    // remove_all_worn's re-read report a stripped Person as still dressed, or vice versa.
    /// <summary>P2-23 seam, same contract as the other params: (incoming, current) -> stored. Return
    /// `current` to model a toggle whose write does not take -- an item that will not activate.</summary>
    public System.Func<bool, bool, bool> Stub_Transform;

    public bool val
    {
        get { return Stub_Item != null ? Stub_Item.active : _val; }
        set
        {
            bool current = Stub_Item != null ? Stub_Item.active : _val;
            bool stored = Stub_Transform == null ? value : Stub_Transform(value, current);
            _val = stored;
            if (Stub_Item != null) Stub_Item.active = stored;
        }
    }

    bool _val;
}

public class JSONStorableString
{
    public System.Func<string, string, string> Stub_Transform;   // (incoming, current) -> stored

    // P4-29. `name` is inherited from JSONStorableParam in real VaM. It matters here because the
    // Keybindings binding list is a List<object> that may carry metadata strings (the "Namespace"
    // convention) alongside the actions, and the NAME is the only thing distinguishing them.
    public string name;

    public JSONStorableString() { }

    public JSONStorableString(string paramName, string startingValue)
    {
        name = paramName;
        _val = startingValue;
    }

    // Task 12. Real (probe): `F SetStringCallback setCallbackFunction`; JSONStorableParam's
    // `F Boolean isStorable`, `F Boolean isRestorable` (both default true in VaM). The callback
    // constructor is the one every plugin uses; csc v4 against VaM's DLLs checks its shape.
    public delegate void SetStringCallback(string val);
    public SetStringCallback setCallbackFunction;
    public bool isStorable = true;
    public bool isRestorable = true;

    public JSONStorableString(string paramName, string startingValue, SetStringCallback callback)
    {
        name = paramName;
        _val = startingValue;
        setCallbackFunction = callback;
    }

    public string val
    {
        get { return _val; }
        set
        {
            string next = Stub_Transform == null ? value : Stub_Transform(value, _val);
            bool changed = next != _val;
            _val = next;
            // Real InternalSetVal (Cecil) calls the callback only when the value CHANGES.
            if (changed && setCallbackFunction != null) setCallbackFunction(_val);
        }
    }

    /// <summary>Real `P String valNoCallback` (Cecil): sets the value without the callback --
    /// MacGruber's Benchmark clears StartScene so (frame-stats segments).</summary>
    public string valNoCallback
    {
        get { return _val; }
        set { _val = value; }
    }

    string _val;
}

public class JSONStorableStringChooser
{
    public System.Func<string, string, string> Stub_Transform;

    public string val
    {
        get { return _val; }
        set { _val = Stub_Transform == null ? value : Stub_Transform(value, _val); }
    }

    // P8-03. Verified real (probe_api.ps1 -Type JSONStorableStringChooser): stores the value
    // without firing the chooser's callback -- how a caller that already ran the callback's work
    // keeps the chooser (what VaM's UI, get_param and scene save read) in step.
    public string valNoCallback
    {
        get { return _val; }
        set { _val = value; }
    }

    string _val;
}

public class JSONStorableUrl
{
    public System.Func<string, string, string> Stub_Transform;

    public string val
    {
        get { return _val; }
        set { _val = Stub_Transform == null ? value : Stub_Transform(value, _val); }
    }

    // P3-42. VaM builds a preset storable's "presetBrowsePath" with pm.GetStoreFolderPath(true) as
    // its suggestedPath and pm.storeName + "_" as its fileRemovePrefix, then REGISTERS it
    // (PresetManagerControl.Init -> JSONStorable.RegisterUrl). That makes these two the public way
    // to learn where a preset for this atom+kind belongs -- the PresetManager itself is not
    // reachable from a JSONStorable. save_look reads them instead of computing a path, so the
    // directory is always VaM's and only the leaf name is the caller's.
    //
    // Init also builds an identically-valued "loadPresetWithPathUrl" and NEVER registers it (it
    // goes to a file-path action instead), so GetUrlJSONParam cannot see that one. Reading the IL
    // got the value right and the reachability wrong; only a live run told them apart.
    public string suggestedPath;
    public string fileRemovePrefix;

    // Real: P InputField inputField / inputFieldAlt (inherited from JSONStorableString, probe).
    // A url param's own text box; ui set routes a write to it through the param.
    public UnityEngine.UI.InputField inputField { get; set; }
    public UnityEngine.UI.InputField inputFieldAlt { get; set; }

    string _val;
}

// P1-13 (b). Real members (probe_api.ps1 -Type JSONStorableVector3): `P Vector3 val`, `P Vector3
// min`, `P Vector3 max`, `P Boolean constrained`. VaM's own users: HairSimControl 'wind' and
// ClothSimControl 'force' (Cecil scan for `newobj JSONStorableVector3`), plus any plugin.
//
// THE CLAMP IS MODELLED FROM IL, QUIRK INCLUDED: `InternalSetVal` clamps x, y AND z all to
// [_min.x, _max.x] when constrained -- y and z do not use their own bounds. A stub that clamped each
// component to its own axis would be kinder than VaM and hide exactly the read-back disagreement
// set_param has to report.
public class JSONStorableVector3 : JSONStorableParam
{
    public bool constrained;
    public UnityEngine.Vector3 min;
    public UnityEngine.Vector3 max;
    UnityEngine.Vector3 _val;

    public UnityEngine.Vector3 val
    {
        get { return _val; }
        set
        {
            if (constrained)
            {
                value.x = UnityEngine.Mathf.Clamp(value.x, min.x, max.x);
                value.y = UnityEngine.Mathf.Clamp(value.y, min.x, max.x);
                value.z = UnityEngine.Mathf.Clamp(value.z, min.x, max.x);
            }
            _val = value;
        }
    }
}

public class JSONStorableColor
{
    public System.Func<HSVColor, HSVColor, HSVColor> Stub_Transform;

    public HSVColor val
    {
        get { return _val; }
        set { _val = Stub_Transform == null ? value : Stub_Transform(value, _val); }
    }

    HSVColor _val;
}

public struct HSVColor { public float H, S, V; }

/// <summary>P4-29. The Keybindings actions-provider protocol hands these back in a
/// `List&lt;object&gt;` -- so `name` alone was not enough once bindings became invokable. The real
/// type carries the delegate and the owning storable too (Cecil: `F String name`,
/// `F ActionCallback actionCallback`, `F JSONStorable storable`).</summary>
public class JSONStorableAction
{
    public delegate void ActionCallback();

    public string name;
    public ActionCallback actionCallback;
    public JSONStorable storable;

    public JSONStorableAction() { }

    // Task 12: the constructor every plugin registers its actions with.
    public JSONStorableAction(string n, ActionCallback callback)
    {
        name = n;
        actionCallback = callback;
    }

    // Real VaM has this as a property defaulting TRUE, whose setter propagates to the bound
    // Selectable (Cecil: `P Boolean interactable`; the .ctor IL sets the backing field true). It
    // was omitted here at first, which made the "a plugin declared this command invalid right now"
    // case inexpressible -- so the guard `ui click` applies to a greyed-out widget had no
    // counterpart on this surface and nothing could notice.
    public bool interactable = true;
}

/// <summary>P3-05. VaM's typed "load a preset from a FILE PATH" action, registered on every
/// PresetManagerControl via RegisterPresetFilePathAction. It is what makes the apply reachable
/// without reflection: the underlying PresetManagerControl.LoadPresetWithPath method is NOT public,
/// but this action is, and it takes the path as its argument.</summary>
// P1-13 (a). Real (probe -Type JSONStorableActionAudioClip): `F String name`,
// `F AudioClipActionCallback actionCallback`, `F JSONStorable storable`.
public class JSONStorableActionAudioClip
{
    public delegate void AudioClipActionCallback(NamedAudioClip clip);

    public string name;
    public AudioClipActionCallback actionCallback;
    public JSONStorable storable;
}

/// Real: `F SceneFilePathActionCallback actionCallback` (Cecil, 2026-11-18), as the preset one.
public class JSONStorableActionSceneFilePath
{
    public delegate void SceneFilePathActionCallback(string filePath);
    public string name;
    public SceneFilePathActionCallback actionCallback;
    public JSONStorable storable;
}

public class JSONStorableActionPresetFilePath
{
    public delegate void PresetFilePathActionCallback(string filePath);

    public string name;
    public PresetFilePathActionCallback actionCallback;
    public JSONStorable storable;
}

public class JSONStorable : UnityEngine.MonoBehaviour
{
    // P1-5 (b). Real (probe): `M JSONClass GetJSON(Boolean,Boolean,Boolean)`,
    // `M Void RestoreFromJSON(JSONClass,Boolean,Boolean,JSONArray,Boolean setMissingToDefault)`,
    // `M Void LateRestoreFromJSON(JSONClass,Boolean,Boolean,Boolean)`. Backed by Stub_Json;
    // Stub_IgnoredKeys models a key VaM does not take (so the op's read-back can be shown to fire).
    public SimpleJSON.JSONClass Stub_Json = new SimpleJSON.JSONClass();
    public readonly HashSet<string> Stub_IgnoredKeys = new HashSet<string>();
    public int Stub_LateRestoreCalls;
    public SimpleJSON.JSONClass GetJSON(bool includePhysical, bool includeAppearance, bool forceStore)
    {
        return (SimpleJSON.JSONClass)SimpleJSON.JSON.Parse(Stub_Json.ToString(""));
    }
    public void RestoreFromJSON(SimpleJSON.JSONClass jc, bool restorePhysical, bool restoreAppearance,
                                SimpleJSON.JSONArray presetAtoms, bool setMissingToDefault)
    {
        if (jc == null) return;
        if (setMissingToDefault)
        {
            var keep = new SimpleJSON.JSONClass();
            keep["id"] = Stub_Json["id"].Value;
            Stub_Json = keep;
        }
        // A COPY, as VaM's own restore + GetJSON serialise: sharing the caller's nodes would let a
        // read-back "confirm" a nested value by aliasing it.
        foreach (string key in jc.Keys)
            if (!Stub_IgnoredKeys.Contains(key))
                Stub_Json[key] = Stub_DeepCopy(jc[key]);
        if (Stub_AfterRestore != null) Stub_AfterRestore(Stub_Json);
    }
    static SimpleJSON.JSONNode Stub_DeepCopy(SimpleJSON.JSONNode n)
    {
        var obj = n as SimpleJSON.JSONClass;
        if (obj != null)
        {
            var c = new SimpleJSON.JSONClass();
            foreach (string k in obj.Keys) c[k] = Stub_DeepCopy(obj[k]);
            return c;
        }
        var arr = n as SimpleJSON.JSONArray;
        if (arr != null)
        {
            var c = new SimpleJSON.JSONArray();
            for (int i = 0; i < arr.Count; i++) c.Add(Stub_DeepCopy(arr[i]));
            return c;
        }
        return new SimpleJSON.JSONData(n.Value);
    }
    /// <summary>What VaM does to a stored value after restoring it (adds its own defaults to a
    /// trigger action, reformats a float, drops an entry).</summary>
    public System.Action<SimpleJSON.JSONClass> Stub_AfterRestore;
    public void LateRestoreFromJSON(SimpleJSON.JSONClass jc, bool restorePhysical, bool restoreAppearance,
                                    bool setMissingToDefault)
    {
        Stub_LateRestoreCalls++;
    }
    // P3-05. Backed by a real map so the unit tier can execute the apply path AND prove a WRONG
    // storable/action is refused. Returning null unconditionally would make the whole op untestable
    // offline -- which is exactly how the previous implementation's silent no-op survived.
    public readonly Dictionary<string, JSONStorableActionPresetFilePath> Stub_PresetFilePathActions =
        new Dictionary<string, JSONStorableActionPresetFilePath>();

    public List<string> GetPresetFilePathActionNames()
    {
        return new List<string>(Stub_PresetFilePathActions.Keys);
    }

    public bool IsPresetFilePathAction(string actionName)
    {
        return actionName != null && Stub_PresetFilePathActions.ContainsKey(actionName);
    }

    public JSONStorableActionPresetFilePath GetPresetFilePathAction(string actionName)
    {
        JSONStorableActionPresetFilePath a;
        return actionName != null && Stub_PresetFilePathActions.TryGetValue(actionName, out a)
            ? a
            : null;
    }

    // P2-23: FIVE OF SET_PARAM'S SIX BRANCHES WERE UNREACHABLE FROM THE UNIT TIER, because every one
    // of these lookups returned null unconditionally. Only the bool branch was backed by a map, and
    // only because a different task needed it. That is why nothing caught a read-back that never
    // compared anything: there was no offline path into the code that was supposed to do the
    // comparing. Backed by real maps now, with the same get/set semantics VaM has.
    public readonly Dictionary<string, JSONStorableFloat> Stub_FloatParams =
        new Dictionary<string, JSONStorableFloat>();

    public JSONStorableFloat GetFloatJSONParam(string paramName)
    {
        JSONStorableFloat f;
        return paramName != null && Stub_FloatParams.TryGetValue(paramName, out f) ? f : null;
    }
    // Backed by a real map so the unit tier can execute the activation path. VaM registers a
    // "clothing:<uid>" / "hair:<uid>" bool per catalog item and toggling it is how an item is worn;
    // returning null unconditionally made that whole path unreachable offline.
    public readonly Dictionary<string, JSONStorableBool> Stub_BoolParams =
        new Dictionary<string, JSONStorableBool>();

    public JSONStorableBool GetBoolJSONParam(string paramName)
    {
        JSONStorableBool b;
        return paramName != null && Stub_BoolParams.TryGetValue(paramName, out b) ? b : null;
    }
    public readonly Dictionary<string, JSONStorableString> Stub_StringParams =
        new Dictionary<string, JSONStorableString>();

    public JSONStorableString GetStringJSONParam(string paramName)
    {
        JSONStorableString s;
        return paramName != null && Stub_StringParams.TryGetValue(paramName, out s) ? s : null;
    }
    // JSONStorableStringChooser: an ENUM param. Distinct from JSONStorableString and unreachable
    // through it -- a light's renderType/type/shadowResolution are all choosers.
    // P3-12: url (a FILE PATH -- a read surface) and colour (stored as HSV, not RGB).
    public readonly Dictionary<string, JSONStorableUrl> Stub_UrlParams =
        new Dictionary<string, JSONStorableUrl>();

    public JSONStorableUrl GetUrlJSONParam(string paramName)
    {
        JSONStorableUrl u;
        return paramName != null && Stub_UrlParams.TryGetValue(paramName, out u) ? u : null;
    }

    public string GetUrlParamValue(string paramName)
    {
        JSONStorableUrl u = GetUrlJSONParam(paramName);
        return u == null ? null : u.val;
    }

    public void SetUrlParamValue(string paramName, string value)
    {
        JSONStorableUrl u = GetUrlJSONParam(paramName);
        if (u != null) u.val = value;
    }

    public readonly Dictionary<string, JSONStorableColor> Stub_ColorParams =
        new Dictionary<string, JSONStorableColor>();

    public JSONStorableColor GetColorJSONParam(string paramName)
    {
        JSONStorableColor c;
        return paramName != null && Stub_ColorParams.TryGetValue(paramName, out c) ? c : null;
    }

    public HSVColor GetColorParamValue(string paramName)
    {
        JSONStorableColor c = GetColorJSONParam(paramName);
        return c == null ? new HSVColor() : c.val;
    }

    public void SetColorParamValue(string paramName, HSVColor value)
    {
        JSONStorableColor c = GetColorJSONParam(paramName);
        if (c != null) c.val = value;
    }

    // P1-13 (b): VaM's Vector3 accessors (probe_api.ps1 -Type JSONStorable -Filter Vector3).
    public readonly Dictionary<string, JSONStorableVector3> Stub_Vector3Params =
        new Dictionary<string, JSONStorableVector3>();

    public JSONStorableVector3 GetVector3JSONParam(string paramName)
    {
        JSONStorableVector3 v;
        return paramName != null && Stub_Vector3Params.TryGetValue(paramName, out v) ? v : null;
    }

    public UnityEngine.Vector3 GetVector3ParamValue(string paramName)
    {
        JSONStorableVector3 v = GetVector3JSONParam(paramName);
        return v == null ? new UnityEngine.Vector3() : v.val;
    }

    public void SetVector3ParamValue(string paramName, UnityEngine.Vector3 value)
    {
        JSONStorableVector3 v = GetVector3JSONParam(paramName);
        if (v != null) v.val = value;   // IL: TryGetValue -> set_val, else LogError
    }

    public List<string> GetVector3ParamNames() { return new List<string>(Stub_Vector3Params.Keys); }

    public readonly Dictionary<string, JSONStorableStringChooser> Stub_ChooserParams =
        new Dictionary<string, JSONStorableStringChooser>();

    /// <summary>A chooser's legal values. Separate from the param so a test can stage the two
    /// DIFFERENT chooser failures P2-23 splits apart: a value that is not in the list, and a value
    /// that IS in the list and still does not take.</summary>
    public readonly Dictionary<string, List<string>> Stub_ChooserChoices =
        new Dictionary<string, List<string>>();

    public JSONStorableStringChooser GetStringChooserJSONParam(string paramName)
    {
        JSONStorableStringChooser ch;
        return paramName != null && Stub_ChooserParams.TryGetValue(paramName, out ch) ? ch : null;
    }

    public string GetStringChooserParamValue(string paramName)
    {
        JSONStorableStringChooser ch = GetStringChooserJSONParam(paramName);
        return ch == null ? null : ch.val;
    }

    public void SetStringChooserParamValue(string paramName, string value)
    {
        JSONStorableStringChooser ch = GetStringChooserJSONParam(paramName);
        // VaM's chooser SILENTLY IGNORES a value outside its list. Modelling that is the whole point:
        // a stub that stored anything could never produce the disagreement the op checks for.
        if (ch == null) return;
        List<string> choices;
        if (Stub_ChooserChoices.TryGetValue(paramName, out choices)
            && choices != null && !choices.Contains(value)) return;
        ch.val = value;
    }

    public List<string> GetStringChooserJSONParamChoices(string paramName)
    {
        List<string> choices;
        return paramName != null && Stub_ChooserChoices.TryGetValue(paramName, out choices)
            ? choices
            : null;
    }
    // Enumerators for the param classes P3-12 made settable. Without these the params were
    // reachable but undiscoverable.
    // Backed by its real map for the same reason as the two below: save_look's refusal REPORTS the
    // url params a storable actually has (so a name mismatch is diagnosable from the error rather
    // than from a separate live probe), and a null here made that report permanently empty --
    // invisible rather than merely lenient.
    public List<string> GetUrlParamNames() { return new List<string>(Stub_UrlParams.Keys); }
    // FINAL REVIEW C2(b) BACKED THIS WITH ITS REAL MAP -- the FOURTH time this exact "stub blinder
    // than reality" trap has been fixed on this type (GetBoolParamNames, GetStringChooserParamNames,
    // GetUrlParamNames before it). It returned null, and a comment in UiOps.cs asserted VaM had no
    // such method AT ALL, so `ui click`'s param diff could never see a colour change and no test
    // could tell a working colour scan from a missing one. The real assembly HAS it -- re-verified
    // with `probe_api.ps1 -Type JSONStorable -Filter "GetStringParamNames|GetColorParamNames"`,
    // which prints BOTH -- and stub_freshness has always agreed (it checks EXISTENCE, never the
    // body, so a null-returning declaration passed it).
    public List<string> GetColorParamNames() { return new List<string>(Stub_ColorParams.Keys); }
    // P3-43 BACKED THESE TWO WITH THEIR REAL MAPS. They returned null, which made `audio_info`'s
    // whole plugin-config path (the VAMMoan-class case) UNREACHABLE offline -- not "kinder than
    // reality" but invisible: the loop body could never execute, so a test could not tell a working
    // scan from a deleted one. Same failure shape GetBoolParamNames was fixed for below.
    public List<string> GetStringChooserParamNames()
    {
        return new List<string>(Stub_ChooserParams.Keys);
    }
    public List<string> GetFloatParamNames() { return new List<string>(Stub_FloatParams.Keys); }
    // Backed by the same map as GetBoolJSONParam. Returning null made the LIVE-CATALOG view
    // (WornAccordingToCatalog) unreachable offline, which is how an unsound completion signal
    // survived to a live run.
    /// <summary>
    /// Frame at which the catalog stops LISTING its bool params, while any reference already handed
    /// out keeps answering. This models the measured live failure: the op activated through the
    /// bool param, and afterwards content-status found no param for the item at all.
    /// </summary>
    public int Stub_BoolParamsVanishAtFrame;

    /// <summary>
    /// Frame at which vanished params come BACK, modelling a package that is re-mounted. Without
    /// this the stub can only model a PERMANENT drop, and a permanent drop is a condition under
    /// which the retry can never succeed -- so the recovering half of the retry path would have no
    /// test that could distinguish working from broken.
    /// </summary>
    public int Stub_BoolParamsReturnAtFrame;

    public List<string> GetBoolParamNames()
    {
        if (Stub_BoolParamsVanishAtFrame > 0
            && UnityEngine.Time.frameCount >= Stub_BoolParamsVanishAtFrame
            && (Stub_BoolParamsReturnAtFrame <= 0
                || UnityEngine.Time.frameCount < Stub_BoolParamsReturnAtFrame))
            return new List<string>();
        return new List<string>(Stub_BoolParams.Keys);
    }
    // Backed by its real map for the same reason as GetColorParamNames above (FINAL REVIEW C2(b)):
    // a plugin button that updates a STATUS STRING was invisible to `ui click`'s diff, which then
    // reported "none" -- and the natural response to "nothing happened" is to click again, double-
    // firing a non-idempotent handler.
    public List<string> GetStringParamNames() { return new List<string>(Stub_StringParams.Keys); }

    // Task 3 (`ui tree` `prefer`): the PARAM half of the label match -- a name in here that is NOT
    // also a registered action is reported as `param`, not `action` (the fuzzy/exact match still
    // holds, but calling it is not the same deterministic CallAction route). Backed by a real list,
    // same reasoning as GetBoolParamNames above: returning null unconditionally would make the
    // param-match branch permanently unreachable offline, not "kinder than reality".
    public readonly List<string> Stub_AllParamAndActionNames = new List<string>();
    public List<string> GetAllParamAndActionNames() { return new List<string>(Stub_AllParamAndActionNames); }

    // ---- P3-15: VaM's FIVE action registries -------------------------------------------------
    //
    // Backed by real collections, and the calls are RECORDED. `IsAction` used to return false and
    // `CallAction` was an empty body -- the same "the stub models the call, not the semantics"
    // shape that let apply_preset's silent no-op ship green for a whole iteration. A test must be
    // able to observe that the RIGHT registry was called with the right argument, and that a
    // refused registry was NOT called at all.
    public readonly List<string> Stub_Actions = new List<string>();
    public readonly List<string> Stub_StringChooserActions = new List<string>();
    public readonly List<string> Stub_AudioClipActions = new List<string>();
    public readonly List<string> Stub_SceneFilePathActions = new List<string>();

    /// <summary>Every call that reached VaM, as "registry:name" or "registry:name=value".</summary>
    public readonly List<string> Stub_CalledActions = new List<string>();

    public List<string> GetActionNames() { return new List<string>(Stub_Actions); }
    public bool IsAction(string name) { return name != null && Stub_Actions.Contains(name); }
    public void CallAction(string name)
    {
        Stub_CalledActions.Add("action:" + name);
        JSONStorableAction registered;
        if (name != null && Stub_RegisteredActions.TryGetValue(name, out registered)
            && registered.actionCallback != null)
            registered.actionCallback();   // Task 12: a RegisterAction'd callback really runs
    }

    // Task 12. Real (probe): `M Void RegisterString(JSONStorableString)`, `DeregisterString`,
    // `M Void RegisterAction(JSONStorableAction)`, `DeregisterAction`,
    // `M JSONStorableAction GetAction(String)`.
    public readonly Dictionary<string, JSONStorableAction> Stub_RegisteredActions =
        new Dictionary<string, JSONStorableAction>();
    public void RegisterString(JSONStorableString param) { Stub_StringParams[param.name] = param; }
    public void DeregisterString(JSONStorableString param)
    {
        if (param != null) Stub_StringParams.Remove(param.name);
    }
    public void RegisterAction(JSONStorableAction action)
    {
        action.storable = this;
        Stub_RegisteredActions[action.name] = action;
        if (!Stub_Actions.Contains(action.name)) Stub_Actions.Add(action.name);
    }
    public void DeregisterAction(JSONStorableAction action)
    {
        if (action == null) return;
        Stub_RegisteredActions.Remove(action.name);
        Stub_Actions.Remove(action.name);
    }
    public JSONStorableAction GetAction(string name)
    {
        JSONStorableAction a;
        return name != null && Stub_RegisteredActions.TryGetValue(name, out a) ? a : null;
    }

    public List<string> GetStringChooserActionNames()
    {
        return new List<string>(Stub_StringChooserActions);
    }
    public bool IsStringChooserAction(string name)
    {
        return name != null && Stub_StringChooserActions.Contains(name);
    }
    public void CallStringChooserAction(string name, string value)
    {
        Stub_CalledActions.Add("stringChooser:" + name + "=" + value);
    }

    // P1-13 (a): the audio-clip registry is now REACHABLE, through VaM's real accessor -- there is no
    // CallAudioClipAction on JSONStorable (probe: Register/Deregister/GetNames/Is/Get only), so a
    // call is `GetAudioClipAction(name).actionCallback(clip)`. The one reviewed call site is in
    // AtomOps.cs; source_lint bans GetAudioClipAction everywhere else (audio_info stays read-only).
    public readonly Dictionary<string, JSONStorableActionAudioClip> Stub_AudioClipActionObjects =
        new Dictionary<string, JSONStorableActionAudioClip>();

    public List<string> GetAudioClipActionNames()
    {
        var names = new List<string>(Stub_AudioClipActions);
        foreach (string n in Stub_AudioClipActionObjects.Keys) if (!names.Contains(n)) names.Add(n);
        return names;
    }
    public bool IsAudioClipAction(string name)
    {
        return name != null
            && (Stub_AudioClipActions.Contains(name) || Stub_AudioClipActionObjects.ContainsKey(name));
    }
    public JSONStorableActionAudioClip GetAudioClipAction(string name)
    {
        JSONStorableActionAudioClip a;
        return name != null && Stub_AudioClipActionObjects.TryGetValue(name, out a) ? a : null;
    }

    public List<string> GetSceneFilePathActionNames()
    {
        return new List<string>(Stub_SceneFilePathActions);
    }
    public bool IsSceneFilePathAction(string name)
    {
        return name != null && Stub_SceneFilePathActions.Contains(name);
    }
    /// <summary>The action object behind a scene file-path name, when a test staged one.</summary>
    public readonly Dictionary<string, JSONStorableActionSceneFilePath> Stub_SceneFilePathActionObjects =
        new Dictionary<string, JSONStorableActionSceneFilePath>();
    public JSONStorableActionSceneFilePath GetSceneFilePathAction(string name)
    {
        JSONStorableActionSceneFilePath a;
        return name != null && Stub_SceneFilePathActionObjects.TryGetValue(name, out a) ? a : null;
    }

    // Real VaM exposes this GET-ONLY (VaM assigns it once, at registration) -- mirrored faithfully
    // here (fix round 1, Task 3 review): no public setter, so the public shape stays a truthful
    // mirror of the real API. `Stub_SetStoreId` is the test-only affordance instead, the same
    // pattern as every other `Stub_` seam in this file (StageHost's "PluginManager" id already
    // implies the same shortcut for plugin-management tests, this just names it honestly).
    // Real (IL of get_storeId, 2026-12-11): returns `overrideId` when it is set, else the
    // GameObject's name. A BepInEx plugin's storable names itself through overrideId, since every
    // plugin shares the one "BepInEx_Manager" GameObject. The stub falls back to Stub_SetStoreId.
    public string overrideId;
    string _storeId;
    public string storeId { get { return !string.IsNullOrEmpty(overrideId) ? overrideId : _storeId; } }
    public void Stub_SetStoreId(string value) { _storeId = value; }
    public Atom containingAtom;
}

// The plugin object graph the manifest sweep walks (P2-16) and P3-09 manages.
//
// `plugins` IS DECLARED NOW, and privately, on purpose. It was previously left out with a note that
// it is private and reached by reflection -- which meant the reflection helper `PluginsOf` had NO
// offline coverage at all, so nothing could test listing or removal. A PRIVATE field with the real
// name and type is what the runtime lookup expects, and stub_freshness only extracts `public`
// members, so declaring it adds coverage without asking the freshness gate to verify a member the
// public probe cannot see.
public class MVRPluginManager : JSONStorable
{
#pragma warning disable 0169, 0414
    // Reached by name via reflection -- never referenced directly, which is the point.
    List<MVRPlugin> plugins = new List<MVRPlugin>();
#pragma warning restore 0169, 0414

    /// <summary>Test seam: the same list the reflection helper reads.</summary>
    public List<MVRPlugin> Stub_Plugins { get { return plugins; } }

    public int Stub_CreatePluginCalls;
    /// <summary>Set to model VaM refusing to create the entry.</summary>
    public bool Stub_CreatePluginReturnsNull;
    /// <summary>Script controllers a freshly created plugin ends up with, so a test can model BOTH
    /// a script that compiles and one that never does.</summary>
    public int Stub_ScriptControllersOnCreate;
    /// <summary>G-037: the storable id the created plugin's script registers (null: no script yet).</summary>
    public string Stub_ScriptStoreIdOnCreate;

    public MVRPlugin CreatePlugin()
    {
        Stub_CreatePluginCalls++;
        if (Stub_CreatePluginReturnsNull) return null;
        var mp = new MVRPlugin
        {
            uid = "plugin#" + plugins.Count,
            pluginURLJSON = new JSONStorableUrl(),
            scriptControllers = new List<MVRScriptController>(),
        };
        for (int i = 0; i < Stub_ScriptControllersOnCreate; i++)
        {
            MVRScript script = null;
            if (Stub_ScriptStoreIdOnCreate != null)
            {
                script = new MVRScript();
                script.Stub_SetStoreId(Stub_ScriptStoreIdOnCreate);
            }
            mp.scriptControllers.Add(new MVRScriptController { script = script });
        }
        plugins.Add(mp);
        return mp;
    }

    /// <summary>Model VaM ACCEPTING the removal and doing nothing. RemovePluginWithUID returns
    /// void, so without this the "verify by re-reading the list" check is untestable -- a mutation
    /// hardcoding removed=true survived precisely because the stub always really removed.</summary>
    public bool Stub_RemoveIsNoOp;

    public void RemovePluginWithUID(string uid)
    {
        if (Stub_RemoveIsNoOp) return;
        for (int i = plugins.Count - 1; i >= 0; i--)
            if (plugins[i] != null && plugins[i].uid == uid) plugins.RemoveAt(i);
    }

    // P8-04. What a reload can do, modelled so each outcome is testable: VaM rebuilds the script
    // (NEW controller instances), changes nothing, or the recompile fails and none come back.
    public enum ReloadMode { Replace, NoOp, NeverCompiles }
    public ReloadMode Stub_Reload;
    public int Stub_ReloadCalls;

    public void ReloadPluginWithUID(string uid)
    {
        Stub_ReloadCalls++;
        foreach (var mp in plugins)
        {
            if (mp == null || mp.uid != uid) continue;
            if (Stub_Reload == ReloadMode.Replace)
                mp.scriptControllers = new List<MVRScriptController> { new MVRScriptController() };
            else if (Stub_Reload == ReloadMode.NeverCompiles)
                mp.scriptControllers.Clear();
        }
    }
}

public class MVRScript : JSONStorable
{
    // Real (probe): `M Void Init()` (virtual: every plugin overrides it).
    public virtual void Init() { }
}

public class MVRScriptController
{
    public MVRScript script;

    // Task 3 (`ui tree` `prefer`): the Transform a plugin's custom UI panel is built under. Real
    // VaM parents every widget of that panel somewhere under this, which is what makes it the
    // ground truth for "which plugin does this widget belong to" -- see UiOps.cs's
    // TryResolveWidgetOwner, which walks a widget's transform.parent chain looking for it.
    public UnityEngine.Transform customUI;

    // Verified real (probe_api.ps1 -Type MVRScriptController): M OpenUI(), M CloseUI(). IL of both:
    // a null-check then customUI.gameObject.SetActive(true / false) -- nothing else, in particular
    // no other panel is touched. Modelled exactly that way, plus call counts so a test can prove the
    // bridge WRAPS VaM's call rather than poking the GameObject itself.
    public int Stub_OpenUICalls;
    public int Stub_CloseUICalls;

    /// <summary>Models a plugin that re-opens its own panel from OnDisable: CloseUI runs, the panel
    /// stays up. Lets a test prove `close` verifies by effect.</summary>
    public bool Stub_CloseUIIgnored;

    public void OpenUI()
    {
        Stub_OpenUICalls++;
        if (customUI != null) customUI.gameObject.SetActive(true);
    }

    public void CloseUI()
    {
        Stub_CloseUICalls++;
        if (customUI != null && !Stub_CloseUIIgnored) customUI.gameObject.SetActive(false);
    }
}

public class MVRPlugin
{
    public string uid;
    public JSONStorableUrl pluginURLJSON;
    public List<MVRScriptController> scriptControllers;
}

// P3-11: a controller's Transform is NOT a JSONStorable param, which is exactly why the generic
// get/set surface cannot reach it and this needed its own op.
public class FreeControllerV3 : JSONStorable
{
    // `transform` is INHERITED from Component, exactly as in real Unity -- not redeclared here.
    // So is `name`, since P3-43 declared it on Object where Unity has it.
    // DEFAULT "On", because in VaM a controller ALWAYS has a state -- there is no null. They used
    // to default to null, and `TransformCo` reads both with .ToString() before doing anything, so
    // any fixture that staged a controller without setting BOTH crashed inside the coroutine with a
    // bare NRE. That is a stub being UNFAITHFUL in the nullable direction: it made a shape reality
    // cannot produce, and the first test to hit it lost time to a fault that was not in the code.
    public object currentPositionState { get; set; }
    public object currentRotationState { get; set; }

    // P1-14 (b). Verified real (probe_api.ps1 -Type FreeControllerV3): `P Boolean isGrabbing`,
    // `P Boolean possessed`. The motion driver yields to either: the user's hand is the brake.
    public bool isGrabbing { get; set; }
    public bool possessed { get; set; }

    // G-018. Verified real (possess_probe / IL): P Boolean possessable, and canGrabPosition /
    // canGrabRotation getters. VaM offers a possess sphere only for a controller that is
    // possessable AND can grab position or rotation. Defaults true (a Person's head/hands/feet are);
    // a test that needs an excluded controller says so.
    bool _possessable = true, _canGrabPosition = true, _canGrabRotation = true;   // C# 5: no initializers
    public bool possessable { get { return _possessable; } set { _possessable = value; } }
    public bool canGrabPosition { get { return _canGrabPosition; } set { _canGrabPosition = value; } }
    public bool canGrabRotation { get { return _canGrabRotation; } set { _canGrabRotation = value; } }

    // Task 4 (`ui activate`, atom scope). Verified real (probe_api.ps1 -Type FreeControllerV3):
    // `P Boolean selected`. IL (Task 1 spike): `set_selected(true)` calls `ShowGUI()` when the
    // controller is not `guihidden`, which activates the WHOLE `UITransforms[]` array -- that is
    // the mechanism the atom-scope candidate sequence leans on. Modelled as a plain flag: the stub
    // does not simulate ShowGUI's side effect (nothing here derives `activeInHierarchy` from an
    // ancestor walk -- see GameObject.Stub_ActiveInHierarchy), so a test stages the OUTCOME
    // directly rather than the mechanism.
    public bool selected { get; set; }

    // P1-6 (d). Real: `F Transform[] UITransforms` -- the atom's built-in panel roots, which VaM's
    // SelectController (ShowGUI) activates. Live 2026-11-12: a Person has ONE, "UIPlaceHolderModel".
    public UnityEngine.Transform[] UITransforms;

    // P7-03. Verified real (probe_api.ps1 -Type FreeControllerV3): `P Rigidbody followWhenOffRB`,
    // the body part this controller drives -- what MOVES, as opposed to the target handle.
    public UnityEngine.Rigidbody followWhenOffRB { get; set; }

    // P7-07. Verified real: VaM's own string setters (IL: Enum.Parse, and an invalid name only
    // LogErrors -- which is why pose_apply validates names before calling them).
    // P8-03: every setter below records itself in Stub_Calls, so a test can assert the ORDER the
    // op calls VaM in and that a refusal called nothing. Stub_IgnoreState makes the setter given
    // exactly that value leave the state as it was. Real VaM's string setter cannot decline a
    // VALID name (IL: Enum.Parse -> stfld), so this is not a VaM behaviour: it is the only way to
    // reach the link op's read-back check, which stays as a defence against any future path that
    // does (review M2, P8-03).
    public readonly List<string> Stub_Calls = new List<string>();
    public string Stub_IgnoreState;
    public void SetPositionStateFromString(string s)
    {
        Stub_Calls.Add("pos:" + s);
        if (s != Stub_IgnoreState) currentPositionState = s;
    }
    public void SetRotationStateFromString(string s)
    {
        Stub_Calls.Add("rot:" + s);
        if (s != Stub_IgnoreState) currentRotationState = s;
    }

    // P8-03. Verified real (probe_api.ps1 -Type FreeControllerV3; IL read 2026-10-14):
    // - SetLinkToAtom(uid) sets the PRIVATE linkToAtomUID only when GetAtomByUid(uid) is non-null;
    //   an unknown uid, "" included, is a silent no-op.
    // - SetLinkToRigidbodyObject(name) calls SetLinkToRigidbody(linkToAtomUID + ":" + name), and
    //   does nothing when linkToAtomUID is unset.
    // - SetLinkToRigidbody(full) sets linkToRB = SuperController.RigidbodyNameToRigidbody(full).
    string _stubLinkToAtomUID;
    public UnityEngine.Rigidbody linkToRB { get; set; }

    // P8-03. Verified real (public field). IL: set_currentPositionState does nothing while it is
    // false, and Init registers the positionState/rotationState choosers only when it is true.
    public bool stateCanBeModified = true;
    public void SetLinkToAtom(string uid)
    {
        Stub_Calls.Add("atom:" + uid);
        var sc = SuperController.singleton;
        if (sc != null && sc.GetAtomByUid(uid) != null) _stubLinkToAtomUID = uid;
    }
    public void SetLinkToRigidbodyObject(string name)
    {
        Stub_Calls.Add("rbObject:" + name);
        if (_stubLinkToAtomUID != null) SetLinkToRigidbody(_stubLinkToAtomUID + ":" + name);
    }
    // Stub_IgnoreLink models the silent no-op the IL allows (e.g. the atom field never set): the
    // call is recorded and linkToRB is left as it was.
    public bool Stub_IgnoreLink;
    public void SetLinkToRigidbody(string full)
    {
        Stub_Calls.Add("rb:" + full);
        var sc = SuperController.singleton;
        if (sc != null && !Stub_IgnoreLink) linkToRB = sc.RigidbodyNameToRigidbody(full);
    }

    // P7-06. Verified real (probe_api.ps1 -Type FreeControllerV3): the HOLD springs that decide how
    // hard a controller pulls its body toward the target -- a 15 deg chest lean came out -0.8 deg live
    // because the chest's rotation spring (100) lost to the others (2000).
    public float RBHoldPositionSpring { get; set; }
    public float RBHoldPositionDamper { get; set; }
    public float RBHoldPositionMaxForce { get; set; }
    public float RBHoldRotationSpring { get; set; }
    public float RBHoldRotationDamper { get; set; }
    public float RBHoldRotationMaxForce { get; set; }

    public FreeControllerV3()
    {
        currentPositionState = "On";
        currentRotationState = "On";
        Stub_All.Add(this);
    }

    // P05-4 (c), audit 05 I7 c: in VaM an "Off" controller FOLLOWS its body every frame (that is what
    // followWhenOffRB means), so a handle written while Off snaps back and the write does not hold --
    // knees and elbows are Off by default. The stub kept whatever it was given, so a transform test
    // on a knee passed here and failed in VaM. Wired to Time.Stub_FrameAdvanced by the test world.
    public static readonly List<FreeControllerV3> Stub_All = new List<FreeControllerV3>();
    public static void Stub_FollowBodies()
    {
        foreach (var fc in Stub_All)
        {
            if (fc.followWhenOffRB == null || fc.currentPositionState == null) continue;
            if (fc.currentPositionState.ToString() == "Off")
                fc.transform.position = fc.followWhenOffRB.position;
        }
    }
}

// ---- P3-43: VaM's audio surface, modelled so a READ can be proved to be a read -----------------
//
// EVERY MUTATOR IS PRESENT ON PURPOSE. A stub that only modelled the getters could not tell a
// read-only op from one that plays a clip -- both would look identical. So the play/stop/queue
// methods exist and RECORD themselves into Stub_Mutations, and the settable properties record too.
// A test then asserts that list is EMPTY after audio_info runs, which is evidence rather than
// assertion. (The standing hard constraint is that nothing may ever become audible.)

/// <summary>VaM's clip identity. Fields verified against Assembly-CSharp (P3-43).</summary>
public class NamedAudioClip
{
    // Real (probe): `F AudioClip sourceClip` -- the decoded clip; URLAudioClip.ready means
    // it is non-null.
    public UnityEngine.AudioClip sourceClip;
    public string uid;
    public string displayName;
    public string category;

    public readonly List<string> Stub_Mutations = new List<string>();

    public void Test() { Stub_Mutations.Add("Test"); }
}

/// <summary>VaM's per-atom audio source. `AudioSourceControl` in Assembly-CSharp.</summary>
public class AudioSourceControl : JSONStorable
{
    public NamedAudioClip playingClip;
    public UnityEngine.AudioSource audioSource;

    public readonly List<string> Stub_Mutations = new List<string>();

    float _volume, _pitch;
    bool _loop;

    public float volume
    {
        get { return _volume; }
        set { Stub_Mutations.Add("volume="); _volume = value; }
    }
    public float pitch
    {
        get { return _pitch; }
        set { Stub_Mutations.Add("pitch="); _pitch = value; }
    }
    public bool loop
    {
        get { return _loop; }
        set { Stub_Mutations.Add("loop="); _loop = value; }
    }

    /// <summary>Set the read-only-looking values WITHOUT recording a mutation, so a test can stage
    /// a source without poisoning the very evidence it is about to check.</summary>
    public void Stub_Stage(float vol, float p, bool lp)
    {
        _volume = vol;
        _pitch = p;
        _loop = lp;
    }

    public void PlayNow(NamedAudioClip c) { Stub_Mutations.Add("PlayNow"); }
    public void PlayNext(NamedAudioClip c) { Stub_Mutations.Add("PlayNext"); }
    public void PlayNowLoop(NamedAudioClip c) { Stub_Mutations.Add("PlayNowLoop"); }
    public void PlayIfClear(NamedAudioClip c) { Stub_Mutations.Add("PlayIfClear"); }
    public void PlayNextClearQueue(NamedAudioClip c) { Stub_Mutations.Add("PlayNextClearQueue"); }
    public void PlayNowClearQueue(NamedAudioClip c) { Stub_Mutations.Add("PlayNowClearQueue"); }
    public void QueueClip(NamedAudioClip c) { Stub_Mutations.Add("QueueClip"); }
    public void Stop() { Stub_Mutations.Add("Stop"); }
    public void StopLoop() { Stub_Mutations.Add("StopLoop"); }
    public void StopAndClearQueue() { Stub_Mutations.Add("StopAndClearQueue"); }
    public void ClearQueue() { Stub_Mutations.Add("ClearQueue"); }
    public void Pause() { Stub_Mutations.Add("Pause"); }
    public void UnPause() { Stub_Mutations.Add("UnPause"); }
    public void TogglePause() { Stub_Mutations.Add("TogglePause"); }
}

/// <summary>VaM's scene-wide clip registry. `AudioClipManager` in Assembly-CSharp; the live
/// instance is `URLAudioClipManager.singleton`, whose base this is.</summary>
public class AudioClipManager : JSONStorable
{
    public readonly Dictionary<string, List<NamedAudioClip>> Stub_Categories =
        new Dictionary<string, List<NamedAudioClip>>();
    public readonly List<string> Stub_Mutations = new List<string>();

    public List<string> GetCategories() { return new List<string>(Stub_Categories.Keys); }

    public List<NamedAudioClip> GetCategoryClips(string category)
    {
        List<NamedAudioClip> clips;
        return category != null && Stub_Categories.TryGetValue(category, out clips)
            ? clips
            : new List<NamedAudioClip>();
    }

    public NamedAudioClip GetClip(string uid)
    {
        foreach (var kv in Stub_Categories)
            foreach (NamedAudioClip c in kv.Value)
                if (c.uid == uid) return c;
        return null;
    }

    public void TestClip(NamedAudioClip c) { Stub_Mutations.Add("TestClip"); }
    public void RemoveAllClips() { Stub_Mutations.Add("RemoveAllClips"); }
}

public class URLAudioClipManager : AudioClipManager
{
    public static URLAudioClipManager singleton;

    // Task 13 item 2. Real (probe): `M URLAudioClip QueueClip(String,String,Boolean)`. Its IL: the
    // uid is the file name alone (URLToUid strips the folders); a uid already in the library, or an
    // empty url, returns null and adds nothing; otherwise a new URLAudioClip (category "web",
    // displayName = the file name when none is given) is added and loads asynchronously. Recorded.
    public bool Stub_RefuseQueue;
    public System.Action<URLAudioClip> Stub_OnQueue;

    public URLAudioClip QueueClip(string url, string displayName, bool fromRestore)
    {
        Stub_Mutations.Add("QueueClip:" + url);
        if (Stub_RefuseQueue || string.IsNullOrEmpty(url)) return null;
        // URLToUid computes a backslash Replace and DISCARDS it (IL `pop`): only '/' splits.
        string uid = System.Text.RegularExpressions.Regex.Replace(url, ".*/", "");
        if (GetClip(uid) != null) return null;
        var clip = new URLAudioClip
        {
            uid = uid,
            url = url,
            displayName = displayName ?? uid,
            category = "web",
        };
        Stub_Add(clip);
        if (Stub_OnQueue != null) Stub_OnQueue(clip);
        return clip;
    }

    /// <summary>Stage a clip already in the library (not recorded as a mutation).</summary>
    public void Stub_Add(NamedAudioClip clip)
    {
        List<NamedAudioClip> list;
        string cat = clip.category ?? "web";
        if (!Stub_Categories.TryGetValue(cat, out list))
        {
            list = new List<NamedAudioClip>();
            Stub_Categories[cat] = list;
        }
        list.Add(clip);
    }
}

/// <summary>Task 13 item 2. VaM's scene-library clip loaded from a path (probe, base
/// NamedAudioClip: `F String url`, `F Boolean error`, `P Boolean ready`, `P String errorMsg`).
/// The stub's load completes after a staged number of frames, or fails with a staged message.</summary>
public class URLAudioClip : NamedAudioClip
{
    public string url;
    public bool error;

    int _readyAt = -1;
    int _errorAt = -1;
    int _removedAt = -1;
    public float Stub_SourceLength = 0.1f;
    string _errorMsg;
    bool _readyStaged;

    public bool ready
    {
        get
        {
            bool r = _readyStaged || (_readyAt >= 0 && UnityEngine.Time.frameCount >= _readyAt);
            if (r && sourceClip == null)
                sourceClip = new UnityEngine.AudioClip { name = uid, length = Stub_SourceLength };
            return r;
        }
        set { _readyStaged = value; }
    }

    // Real (probe): `P Boolean removed`. VaM's queue skips a removed clip: neither ready nor
    // error ever follows.
    public bool removed
    {
        get { return _removedAt >= 0 && UnityEngine.Time.frameCount >= _removedAt; }
    }

    public int Stub_RemovedAfterFrames
    {
        set { _removedAt = UnityEngine.Time.frameCount + value; }
    }

    public string errorMsg
    {
        get
        {
            if (_errorAt >= 0 && UnityEngine.Time.frameCount >= _errorAt) error = true;
            return error ? _errorMsg : null;
        }
        set { _errorMsg = value; }
    }

    public int Stub_ReadyAfterFrames
    {
        set { _readyAt = UnityEngine.Time.frameCount + value; }
    }

    public void Stub_ErrorAfterFrames(int frames, string message)
    {
        _errorAt = UnityEngine.Time.frameCount + frames;
        _errorMsg = message;
    }
}

/// <summary>P1-13 (a). VaM's BUILT-IN clip library (probe: `F EmbeddedAudioClipManager singleton`,
/// base AudioClipManager) -- the clips that ship with the game, beside the scene's URL clips.</summary>
public class EmbeddedAudioClipManager : AudioClipManager
{
    public static EmbeddedAudioClipManager singleton;
}

/// <summary>P6-04. VaM's character runtime. Verified real (probe_api.ps1 -Type DAZCharacterRun):
/// P Boolean doSnap, P Vector3[] snappedSkinnedVertices. While doSnap is on, VaM fills the snapped
/// arrays from the skinning pass (the path ExportCurrentCharacterOBJ uses). The stub keeps whatever a
/// test staged and RECORDS that doSnap was raised, so a test can tell an op that asked VaM for a
/// snapshot from one that read a stale array.</summary>
public class DAZCharacterRun : UnityEngine.MonoBehaviour
{
    bool _doSnap;
    public int Stub_SnapRequests;

    public bool doSnap
    {
        get { return _doSnap; }
        set
        {
            bool raised = value && !_doSnap;
            if (raised) Stub_SnapRequests++;
            _doSnap = value;
            if (raised && Stub_OnSnap != null) Stub_OnSnap();
        }
    }

    public UnityEngine.Vector3[] snappedSkinnedVertices { get; set; }

    // G-035 (Cecil, 2026-11-28): F DAZMergedSkinV2 skin; P snappedMorphedUVVertices,
    // P snappedMorphedUVNormals. Stub_OnSnap runs when doSnap is raised, so a test can make the
    // snapshot follow the morphs it set (VaM fills the arrays from the skinning pass then).
    public DAZMergedSkinV2 skin;
    public UnityEngine.Vector3[] snappedMorphedUVVertices { get; set; }
    public UnityEngine.Vector3[] snappedMorphedUVNormals { get; set; }
    public System.Action Stub_OnSnap;
}

/// <summary>G-035. Verified real (Cecil): DAZSkinV2 F dazMesh, F nodes, F root, F materialsEnabled,
/// P hasGeneralWeights, M GetMesh(). The stub returns the mesh a test staged.</summary>
public class DAZSkinV2 : UnityEngine.MonoBehaviour
{
    public DAZMesh dazMesh;
    public DAZSkinV2Node[] nodes;
    public DAZBones root;
    public bool[] materialsEnabled;
    public bool hasGeneralWeights { get; set; }
    public UnityEngine.Mesh Stub_Mesh;
    public UnityEngine.Mesh GetMesh() { return Stub_Mesh; }
}

public class DAZMergedSkinV2 : DAZSkinV2 { }

public class DAZSkinV2Node
{
    public string name;
    public DAZSkinV2VertexWeights[] weights;
    public DAZSkinV2GeneralVertexWeights[] generalWeights;
    public int[] fullyWeightedVertices;
}

public class DAZSkinV2VertexWeights
{
    public int vertex;
    public float xweight;
    public float yweight;
    public float zweight;
}

public class DAZSkinV2GeneralVertexWeights
{
    public int vertex;
    public float weight;
}

public class DAZBones : UnityEngine.MonoBehaviour
{
    public DAZBone[] dazBones;
}

/// <summary>G-035. Verified real: P morphedWorldPosition, P morphedLocalToWorldMatrix, F parentBone.</summary>
public class DAZBone : JSONStorable
{
    public UnityEngine.Vector3 morphedWorldPosition { get; set; }
    public UnityEngine.Matrix4x4 morphedLocalToWorldMatrix { get; set; }
    public DAZBone parentBone;
}

/// <summary>G-035. Verified real: F materials, P numBaseVertices, P uvVertToBaseVert, P materialNames.</summary>
public class DAZMesh : UnityEngine.MonoBehaviour
{
    public UnityEngine.Material[] materials;
    public int numBaseVertices { get; set; }
    public System.Collections.Generic.Dictionary<int, int> uvVertToBaseVert { get; set; }
    public string[] materialNames { get; set; }
}

/// <summary>G-035. Verified real: F dazMesh, F GPUmaterials, P Mesh; PRIVATE _drawVerts and
/// _drawVerticesBuffer (the export reflects both; scripts/reflection_names.py checks they still
/// exist). The Stub_ setters write the private fields a test cannot reach otherwise.</summary>
public class DAZSkinWrap : UnityEngine.MonoBehaviour
{
    public DAZMesh dazMesh;
    public UnityEngine.Material[] GPUmaterials;
    public UnityEngine.Mesh Mesh { get; set; }
#pragma warning disable 0649, 0169, 0414
    UnityEngine.Vector3[] _drawVerts;
    UnityEngine.ComputeBuffer _drawVerticesBuffer;
#pragma warning restore 0649, 0169, 0414
    public void Stub_SetDrawVerts(UnityEngine.Vector3[] v) { _drawVerts = v; }
    public void Stub_SetDrawBuffer(UnityEngine.ComputeBuffer b) { _drawVerticesBuffer = b; }
}

// G-018. Verified real (probe_api.ps1 -Type SelectTarget): base MonoBehaviour, F String
// selectionName, M SetColor(Color). One sphere of an active select mode.
public class SelectTarget : UnityEngine.MonoBehaviour
{
    public string selectionName;
}

public class Atom : JSONStorable
{
    // P1-7. Real: P Atom parentAtom, M Void SetParentAtom(Atom).
    public Atom parentAtom { get; set; }
    public void SetParentAtom(Atom parent) { parentAtom = parent; }
    // P05-4 (e): VaM's own flag; RemoveAtom leaves a destroyed atom alone.
    public bool destroyed;
    // A REAL registry (P3-03), so the unit tier can hang a geometry storable off a Person instead
    // of every storable lookup returning null and the code under it never running. Empty by
    // default, so an atom nobody populated behaves exactly as before.
    public readonly Dictionary<string, JSONStorable> Stub_Storables =
        new Dictionary<string, JSONStorable>();

    // P7-03. Verified real (probe_api.ps1 -Type Atom): `P Boolean isPhysicsFrozen`. IL: set by
    // SyncFreezePhysics when freezePhysics, the scene's temp freeze OR grab-freeze is on, and it locks
    // every rigidbody (constraints = FreezeAll). Settable here so a test can stage a freeze.
    // REAL SHAPE (IL, review of P7-07): `isPhysicsFrozen` is an AGGREGATE set by SyncFreezePhysics
    // from _tempFreezePhysics || _freezePhysics || _grabFreezePhysics. `SetFreezePhysics` writes ONLY
    // the atom's own flag (`freezePhysicsJSON`). Modelling the aggregate as a plain property hid a bug
    // that wrote a temporary freeze into the own flag. Setting `isPhysicsFrozen` here stages a
    // TEMPORARY cause (scene temp freeze / grab); a user's own freeze is `freezePhysicsJSON.val`.
    public JSONStorableBool freezePhysicsJSON = new JSONStorableBool();
    public bool Stub_TempFreeze;
    public bool isPhysicsFrozen
    {
        get { return freezePhysicsJSON.val || Stub_TempFreeze; }
        set { Stub_TempFreeze = value; }
    }

    // P7-07. Verified real (probe_api.ps1 -Type Atom): SetCollisionEnabled / collisionEnabled /
    // SetFreezePhysics / rigidbodies. Every call is recorded so a test can prove ORDER and that the
    // PRIOR state is what gets restored.
    bool _collision = true;
    public bool collisionEnabled { get { return _collision; } }
    public readonly List<bool> Stub_CollisionCalls = new List<bool>();
    public readonly List<bool> Stub_FreezeCalls = new List<bool>();
    /// <summary>Runs on every SetCollisionEnabled, so a test can make a restore THROW (an atom
    /// destroyed mid-sequence throws from its storable callbacks).</summary>
    public System.Action<bool> Stub_OnSetCollision;
    public void SetCollisionEnabled(bool b)
    {
        Stub_CollisionCalls.Add(b);
        if (Stub_OnSetCollision != null) Stub_OnSetCollision(b);
        _collision = b;
    }
    public void SetFreezePhysics(bool b) { Stub_FreezeCalls.Add(b); freezePhysicsJSON.val = b; }
    public UnityEngine.Rigidbody[] rigidbodies { get; set; }

    /// <summary>
    /// Storables that only register once the item's mesh finishes loading, plus the frame that
    /// happens on. This models the ONLY honest "the asset really instantiated" signal: an item's
    /// material/sim sub-storables appear late and nothing the plugin does makes them appear sooner.
    /// </summary>
    public readonly Dictionary<string, JSONStorable> Stub_PendingStorables =
        new Dictionary<string, JSONStorable>();

    public int Stub_StorablesArriveAtFrame;

    /// <summary>
    /// Frame at which the item's storables VANISH again. Models the measured live case: an item can
    /// satisfy every load signal and then be gone seconds later, because a package scan unregistered
    /// its package underneath it. Without this the false-positive path is untestable.
    /// </summary>
    public int Stub_StorablesVanishAtFrame;

    public List<string> GetStorableIDs()
    {
        if (Stub_PendingStorables.Count > 0
            && UnityEngine.Time.frameCount >= Stub_StorablesArriveAtFrame)
        {
            foreach (var kv in Stub_PendingStorables) Stub_Storables[kv.Key] = kv.Value;
            Stub_PendingStorables.Clear();
        }
        if (Stub_StorablesVanishAtFrame > 0
            && UnityEngine.Time.frameCount >= Stub_StorablesVanishAtFrame)
        {
            Stub_Storables.Clear();
        }
        return new List<string>(Stub_Storables.Keys);
    }

    /// <summary>
    /// P4-29. Storables this atom RESOLVES BY ID but does NOT enumerate. Measured live, not
    /// invented: on the SESSION host atom `GetStorableIDs()` comes back EMPTY while
    /// `GetStorableByID("plugin#0_JayJayWon.BrowserAssist")` returns the real script. The first
    /// bindings sweep therefore reported `probed: 0` on a host whose plugin it could invoke
    /// moments later -- a contradiction no test could reproduce while the stub kept the two
    /// accessors in lockstep, i.e. a fixture kinder than reality hiding the exact failure.
    /// </summary>
    public readonly Dictionary<string, JSONStorable> Stub_UnlistedStorables =
        new Dictionary<string, JSONStorable>();

    public JSONStorable GetStorableByID(string id)
    {
        if (id == null) return null;
        JSONStorable s;
        if (Stub_Storables.TryGetValue(id, out s)) return s;
        return Stub_UnlistedStorables.TryGetValue(id, out s) ? s : null;
    }
    public string uid { get; set; }
    public string type;
    public FreeControllerV3[] freeControllers { get; set; }
    public FreeControllerV3 mainController;

    // P3-43. VaM's OWN audio-source list for an atom, and the reason audio_info does not walk every
    // storable guessing which ones make sound. Found by reading
    // SuperController.GetAudioSourceControlNamesInAtom, whose IL goes straight through this
    // property -- so this is the route, and the SuperController name/lookup pair is a detour.
    public AudioSourceControl[] audioSourceControls { get; set; }

    // P4-17. VaM exposes THREE rigidbody arrays: `rigidbodies` (everything, ~452 on a Person --
    // mostly colliders), `linkableRigidbodies` (~68 -- the named, link-target-worthy set, which is
    // the anatomy an agent reasons about) and `realRigidbodies`. list_body_parts reads the LINKABLE
    // set; the others are named here so the choice is visible rather than looking like the only
    // option. It is a plain backing field in VaM (`get_linkableRigidbodies` is a bare ldfld), so it
    // can legitimately be null on an atom that has none.
    public UnityEngine.Rigidbody[] linkableRigidbodies { get; set; }
    // B3. Verified real (probe_api): a public Transform field. set_parent attaches a child under
    // it (IL of Atom.set_parentAtom), or under the atom's own transform when it is null.
    public UnityEngine.Transform childAtomContainer;

    // P3-14. `on` and `hidden` really move here, so the unit tier can prove the op READS BACK rather
    // than echoing what it was asked for.
    public bool on { get; private set; }
    public bool hidden { get; set; }

    public Atom() { on = true; }

    public void SetOn(bool value) { on = value; }

    /// <summary>The appearance preset last applied, and the count -- so a test can prove the
    /// op called VaM's own loader rather than reporting success on its own.</summary>
    public string Stub_LastAppearancePreset;
    public int Stub_AppearancePresetLoads;
    /// <summary>Set to make VaM refuse the preset, modelling a bad or missing .vap.</summary>
    public string Stub_AppearancePresetThrows;
    /// <summary>The OTHER two loaders are recorded SEPARATELY, not into a shared counter: the whole
    /// risk in a kind-dispatched op is calling the wrong one, and a shared counter would pass
    /// whichever it called.</summary>
    public string Stub_LastPhysicalPreset;
    public int Stub_PhysicalPresetLoads;
    public string Stub_LastFullPreset;
    public int Stub_FullPresetLoads;

    public void LoadAppearancePreset(string path)
    {
        if (Stub_AppearancePresetThrows != null)
            throw new System.InvalidOperationException(Stub_AppearancePresetThrows);
        Stub_LastAppearancePreset = path;
        Stub_AppearancePresetLoads++;
    }

    public void LoadPhysicalPreset(string path)
    {
        Stub_LastPhysicalPreset = path;
        Stub_PhysicalPresetLoads++;
    }

    public void LoadPreset(string path)
    {
        Stub_LastFullPreset = path;
        Stub_FullPresetLoads++;
    }
}

// P8-10. Verified real (probe_api.ps1 -Type UIButtonTrigger): a UIButton atom's storable, public
// fields `button` and `trigger`. IL: Init wires button.onClick.AddListener(OnButtonClick), which fires
// the trigger -- so the button to press is THIS one, not any Button found under the atom (its edit
// panel and child atoms live in the same hierarchy).
public class UIButtonTrigger : JSONStorable
{
    public UnityEngine.UI.Button button;
}

// P1-14 (a). Verified real (probe_api.ps1): `Trigger` (base System.Object) has `P Boolean active`;
// `CollisionTrigger : JSONStorableTriggerHandler` has `F Trigger trigger`. IL: active is set by
// CollisionTriggerEventHandler.AddCollidingWith / cleared by RemoveCollidingWith -- i.e. "some collider
// that passes the atom filter is inside this trigger volume". A Person's ladder triggers are storables
// under ids observed in saved scenes (LabiaTrigger .. DeeperVaginaTrigger, LipTrigger .. ThroatTrigger).
public class Trigger
{
    public bool active { get; set; }
}

public class JSONStorableTriggerHandler : JSONStorable
{
}

public class CollisionTrigger : JSONStorableTriggerHandler
{
    public Trigger trigger;
}

public class SuperController : UnityEngine.MonoBehaviour
{
    // Settable so the unit tier can install a controller instance. In VaM this is a read-only
    // property; the setter exists only for tests and changes no shape the plugin depends on.
    public static SuperController singleton { get; set; }

    // Task 12. Real (probe): `M Void LogError(String)` (plugins call it statically). Recorded.
    public static readonly List<string> Stub_LoggedErrors = new List<string>();
    public static void LogError(string message) { Stub_LoggedErrors.Add(message); }

    // Spec 9b. Real (probe): `M Void LogMessage(String)` -- VaM's message log, which is its own
    // panel and so is visible in VR, where an IMGUI overlay is not. Recorded.
    public static readonly List<string> Stub_LoggedMessages = new List<string>();
    public static void LogMessage(string message) { Stub_LoggedMessages.Add(message); }

    // Task 13 item 2. Real (probe): `M String NormalizePath(String)` -- what NormalizeMediaPath
    // calls after it also moves the user's file-browser "last media folder", which audio_import
    // must not do. The stub records the call and returns the path with forward slashes.
    public readonly List<string> Stub_NormalizedPaths = new List<string>();
    public readonly Dictionary<string, string> Stub_NormalizeMap =
        new Dictionary<string, string>();
    public string NormalizePath(string path)
    {
        Stub_NormalizedPaths.Add(path);
        string mapped;
        if (path != null && Stub_NormalizeMap.TryGetValue(path, out mapped)) return mapped;
        return path == null ? null : path.Replace("\\", "/");
    }

    // P1-13 (c): VaM's own session-plugin preset manager (probe: `F PresetManagerControl
    // sessionPresetManagerControl`). It lives on the session host atom, whose uid is EMPTY, so it is
    // reachable by this field and never by GetAtomByUid. Null until a test stages one.
    public MeshVR.PresetManagerControl sessionPresetManagerControl;
    // Settable for the same reason as Application.dataPath: in VaM these are read-only engine
    // state, and the unit tier must be able to STAGE a load in progress. Without that, the
    // settle gate (scene committed + frames since the last onSceneLoaded) cannot be tested at
    // all -- which is how load_scene shipped reporting success while VaM was still loading.
    public bool isLoading { get; set; }
    public string LoadedSceneName { get; set; }
    // A real registry, so the C# unit tier can stand up a scene. Returns null for an unknown uid,
    // which is what the real one does and what the item_missing path depends on.
    public readonly Dictionary<string, Atom> Stub_Atoms = new Dictionary<string, Atom>();

    public Atom GetAtomByUid(string uid)
    {
        Atom a;
        return uid != null && Stub_Atoms.TryGetValue(uid, out a) ? a : null;
    }

    // P8-03. Verified real (IL): an `rbMap` lookup keyed "atomUid:rbName" over every atom's
    // linkableRigidbodies; a miss -- "" included -- is null.
    public UnityEngine.Rigidbody RigidbodyNameToRigidbody(string full)
    {
        if (string.IsNullOrEmpty(full)) return null;
        UnityEngine.Rigidbody extra;
        if (Stub_ExtraRigidbodies.TryGetValue(full, out extra)) return extra;
        foreach (var a in Stub_Atoms.Values)
        {
            if (a.linkableRigidbodies == null) continue;
            foreach (var rb in a.linkableRigidbodies)
                if (rb != null && a.uid + ":" + rb.name == full) return rb;
        }
        return null;
    }

    // G-036: rbMap entries that belong to no staged atom -- the `[CameraRig]:LeftHand` /
    // `[CameraRig]:Tracker1` devices Possession Manager links to (resolved live in desktop mode).
    public readonly Dictionary<string, UnityEngine.Rigidbody> Stub_ExtraRigidbodies =
        new Dictionary<string, UnityEngine.Rigidbody>();

    // G-036. Verified real (IL of SyncRigidbodyNames): a copy of rbMap's KEYS, "atomUid:rbName".
    public string[] rigidbodyNames
    {
        get
        {
            var names = new List<string>(Stub_ExtraRigidbodies.Keys);
            foreach (var a in Stub_Atoms.Values)
            {
                if (a.linkableRigidbodies == null) continue;
                foreach (var rb in a.linkableRigidbodies)
                    if (rb != null) names.Add(a.uid + ":" + rb.name);
            }
            return names.ToArray();
        }
    }

    // P8-03. Verified real (IL): the BARE `.name` of each of the atom's linkableRigidbodies, and an
    // empty list for an unknown uid.
    public List<string> GetRigidbodyNamesInAtom(string uid)
    {
        var names = new List<string>();
        Atom a = GetAtomByUid(uid);
        if (a != null && a.linkableRigidbodies != null)
            foreach (var rb in a.linkableRigidbodies)
                if (rb != null) names.Add(rb.name);
        return names;
    }

    /// <summary>
    /// Reverses the order GetAtoms() reports WITHOUT changing the set (P3-31). Real VaM promises no
    /// enumeration order, and a fingerprint that is not order-independent would read a mere
    /// reordering as a change -- making the settle gate wait out its whole budget on every load.
    /// Nothing else in this stub can stage that, and a fixture that cannot stage the condition
    /// hides the bug: without this flag a mutation removing the sort SURVIVED.
    /// </summary>
    public bool Stub_ReverseAtomOrder;

    /// <summary>Review of the B follow-up (Minor 3): called on every GetAtoms, so a test can keep
    /// the atom set changing (a scene that never settles) or observe the load mid-phase.</summary>
    public System.Action Stub_OnGetAtoms;

    public List<Atom> GetAtoms()
    {
        if (Stub_OnGetAtoms != null) Stub_OnGetAtoms();
        var list = new List<Atom>(Stub_Atoms.Values);
        if (Stub_ReverseAtomOrder) list.Reverse();
        return list;
    }

    // P3-14 atom lifecycle. AddAtomByType returns VaM's OWN coroutine -- the plugin runs it and then
    // POLLS, because the atom is not resolvable the instant it returns. The test double reproduces
    // that delay (see Stub_AddAtomDelayFrames) rather than registering instantly, so the poll is actually
    // exercised instead of trivially succeeding on the first attempt.
    public Atom[] atomPrefabs;
    public Atom[] indirectAtomPrefabs;
    public int Stub_AddAtomDelayFrames;
    public string Stub_AddAtomThrows;

    public IEnumerator AddAtomByType(string type, string uid, bool a, bool b, bool c)
    {
        if (Stub_AddAtomThrows != null) throw new Exception(Stub_AddAtomThrows);
        return _AddAtomCo(type, uid);
    }

    IEnumerator _AddAtomCo(string type, string uid)
    {
        for (int i = 0; i < Stub_AddAtomDelayFrames; i++) yield return null;
        bool known = false;
        foreach (var bank in new Atom[][] { atomPrefabs, indirectAtomPrefabs })
        {
            if (bank == null) continue;
            foreach (var p in bank) if (p != null && p.type == type) known = true;
        }
        // An unknown type produces NO atom -- which is VaM's silent-no-op behaviour and the reason
        // the plugin verifies by effect instead of trusting the call.
        if (known)
        {
            Stub_Atoms[uid] = new Atom { uid = uid, type = type };
            if (Stub_OnAtomAdded != null) Stub_OnAtomAdded(Stub_Atoms[uid]);
        }
    }
    // B3: lets a test give an added atom what a real one has -- a main controller and a BODY (its
    // linkable rigidbodies), which in VaM travels from the spawn point after add_atom places the
    // controller.
    public System.Action<Atom> Stub_OnAtomAdded;
    // P05-4 (e), IL-modelled 2026-11-12: real RemoveAtom returns SILENTLY for a null or already
    // `destroyed` atom, and otherwise removes it from the `atoms` dictionary at once, so
    // GetAtomByUid stops finding it immediately. (Was an empty body: success and a silent no-op
    // looked identical to every test.)
    // Real RemoveAtom invokes onAtomRemovedHandlers, then POOLS a poolable atom (Person, live
    // 2026-11-16): the next add of that type can hand back the SAME object. Stub_Pool models that.
    public void RemoveAtom(Atom atom)
    {
        if (atom == null || atom.destroyed) return;
        if (onAtomRemovedHandlers != null) onAtomRemovedHandlers(atom);
        if (atom.uid != null) Stub_Atoms.Remove(atom.uid);
    }
    public delegate void OnAtomRemoved(Atom atom);
    public OnAtomRemoved onAtomRemovedHandlers;
    // Records the path so a test can prove the load was actually STARTED. Waiting for a scene to
    // commit is worthless if the op forgot to call this, and the reply looks identical either way.
    public string Stub_LoadedPath;
    public bool Stub_LoadThrows;
    public void Load(string path)
    {
        if (Stub_LoadThrows) throw new System.Exception("stub load failure");
        Stub_LoadedPath = path;
    }
    // P1-5 (a). Real: `M Void LoadMerge(String)` (IL: LoadInternal(path, merge: true, ...)).
    public string Stub_MergedPath;
    public void LoadMerge(string path) { Stub_MergedPath = path; }
    // P1-7 (c). Real: `M Void NewScene()` (IL: LoadFromJSONEmbed(newJSONEmbedScene) when set, else
    // LoadForEdit(savesDir + newSceneName | newSceneAltName); then loadedName = "").
    public int Stub_NewSceneCalls;
    public void NewScene() { Stub_NewSceneCalls++; LoadedSceneName = ""; }

    // ---- P3-36 checkpoint ----------------------------------------------------------------------
    /// <summary>The scene JSON GetSaveJSON hands back. Settable so a test can stage an
    /// UNSERIALIZABLE storable and reach the drop-and-report fallback.</summary>
    public SimpleJSON.JSONClass Stub_SaveJSON;
    /// <summary>Set to model VaM refusing to serialize at all (returns null / throws).</summary>
    public bool Stub_SaveJSONReturnsNull;
    public string Stub_SaveJSONThrows;
    public int Stub_SaveJSONCalls;

    public SimpleJSON.JSONClass GetSaveJSON(Atom atom, bool includePhysical, bool includeAppearance)
    {
        Stub_SaveJSONCalls++;
        if (Stub_SaveJSONThrows != null)
            throw new System.InvalidOperationException(Stub_SaveJSONThrows);
        if (Stub_SaveJSONReturnsNull) return null;
        if (Stub_SaveJSON != null) return Stub_SaveJSON;
        var jc = new SimpleJSON.JSONClass();
        jc["atoms"] = new SimpleJSON.JSONArray();
        return jc;
    }

    // P3-33. VaM's own animation freeze -- the lever that makes a capture deterministic enough for
    // a golden comparison. The setter and the property are SEPARATE members in the real API, and
    // the op reads the property back rather than trusting the call, so the stub models both.
    // P3-35. `freezeAnimation` is NOT a field read -- it is an AGGREGATE, and modelling it as a
    // plain property is what let a wrong diagnosis stand for three runs. From the real IL:
    //
    //   get_freezeAnimation => _freezeAnimation || _isLoading || _resetSimulation || !_autoSimulation
    //
    // So `SetFreezeAnimation(false)` can succeed on the backing flag while the property still reads
    // true, and a read-back that only checks the property reports "'on' did not take" -- naming the
    // wrong culprit. The stub reproduces the real expression so a test can stage each holder; a stub
    // that returned the field would make the whole condition unreachable from the unit tier.
    bool _freezeAnimation;

    //: TRUE in a normal running VaM, so `!autoSimulation` is false by default and does not
    //: accidentally hold the aggregate on in tests that are not about it.
    public bool autoSimulation { get; set; }

    // G-037 item 7. Real public members (probe 2026-11-27). VaM pauses autoSimulation while any
    // AsyncFlag in a PRIVATE list is held: the world UI's ("World UI Active", ActivateWorldUI),
    // this setting's, a package-plugin confirm prompt's, an atom's physics reset. Only these two
    // holders are publicly readable, so they are what the physicsPaused hint can name.
    public bool pauseAutoSimulation { get; set; }

    public bool freezeAnimation
    {
        // `_resetSimulation` is the fourth term in the real getter. SuperController exposes NO
        // readable accessor for it (the real-assembly compile tier rejected a read), so the plugin
        // can only see it THROUGH this aggregate -- which is exactly how P1-7 (b)'s reset_physics
        // verifies its effect. Modelled here for that reason; there is still no direct accessor.
        get { return _freezeAnimation || isLoading || _resetSimulation || !autoSimulation; }
    }

    // P1-7 (b). Real: `M Void ResetSimulation(Int32,String,Boolean)` (IL: stores pauseFrames, raises
    // a named AsyncFlag and sets `_resetSimulation`; every PauseSimulation overload delegates here).
    bool _resetSimulation;
    public int Stub_LastResetFrames;
    /// <summary>Model a VaM where the call does not raise the flag, so the op's "did not take"
    /// branch can be shown to fire (the real IL cannot refuse; this stages the defensive path).</summary>
    public bool Stub_ResetRefuses;
    public void ResetSimulation(int frames, string name, bool hidden)
    {
        Stub_LastResetFrames = frames;
        if (!Stub_ResetRefuses) _resetSimulation = true;
    }
    /// <summary>The frames ran out: VaM lowers the flag on its own.</summary>
    public void Stub_EndReset() { _resetSimulation = false; }

    // P1-7 (b). Real: `P Boolean showHiddenAtoms`, `M Void ToggleShowHiddenAtoms()`.
    public bool showHiddenAtoms { get; private set; }
    public int Stub_ToggleHiddenCalls;
    public void ToggleShowHiddenAtoms() { Stub_ToggleHiddenCalls++; showHiddenAtoms = !showHiddenAtoms; }

    /// <summary>The backing flag alone, for tests that must prove the SETTER worked even when the
    /// aggregate is masked by another holder.</summary>
    public bool Stub_FreezeFlag { get { return _freezeAnimation; } }

    /// <summary>
    /// Make the setter a NO-OP, modelling a VaM in which SetFreezeAnimation refuses. The current
    /// IL cannot refuse -- it assigns unconditionally -- so this stages the plugin's defensive
    /// "no known holder explains it" branch WITHOUT inventing a fifth term in the aggregate, which
    /// would make the stub disagree with the real getter.
    /// </summary>
    public bool Stub_RefuseFreezeSet;

    public void SetFreezeAnimation(bool b)
    {
        if (Stub_RefuseFreezeSet) return;
        _freezeAnimation = b;
    }

    // VaM's two in-app logs (what the Message Log / Error Log panels show). Verified from IL:
    // SuperController.Error/Message append each line to the PRIVATE string fields `errorLog` /
    // `msgLog` (trimmed to maxLength), and bump the PUBLIC P Int32 errorCount / msgCount.
    // Private here too, so the bridge's field lookup is exercised exactly as against VaM.
#pragma warning disable 0414
    string errorLog = "";
    string msgLog = "";
#pragma warning restore 0414
    public int errorCount { get; private set; }
    public int msgCount { get; private set; }
    public void Stub_Error(string line) { errorLog += line + "\n"; errorCount++; }
    public void Stub_Message(string line) { msgLog += line + "\n"; msgCount++; }

    // G-014. Verified real (probe_api.ps1 -Type SuperController): P GameMode gameMode,
    // P Boolean autoFreezeAnimationOnSwitchToEditMode; nested enum GameMode { Edit, Play } (Edit = 0).
    // The setter is modelled from its IL (dump_method_il -Full): a no-op when the mode is unchanged;
    // otherwise store, SyncGameMode, then -- only when auto-freeze is on --
    // SetFreezeAnimation(_gameMode == Edit), so switching to PLAY UNFREEZES animation.
    public enum GameMode { Edit, Play }

    GameMode _gameMode = GameMode.Play;
    public bool autoFreezeAnimationOnSwitchToEditMode { get; set; }

    /// <summary>Make the setter a no-op, modelling a VaM that refused the switch -- so a test can
    /// prove the op reads the mode BACK instead of trusting the assignment.</summary>
    public bool Stub_RefuseGameModeSet;

    public GameMode gameMode
    {
        get { return _gameMode; }
        set
        {
            if (Stub_RefuseGameModeSet || _gameMode == value) return;
            _gameMode = value;
            if (autoFreezeAnimationOnSwitchToEditMode) SetFreezeAnimation(_gameMode == GameMode.Edit);
        }
    }

    // G-018. Verified real (probe_api.ps1 -Type "SuperController/SelectMode"): the nested enum, in
    // this order. The rest is PRIVATE in VaM and modelled from its IL (2026-11-13; Cecil field types
    // read, not assumed -- the first cut declared List<SelectTarget> and hid that VaM keeps the
    // sphere TRANSFORMS): `selectionInstances` is List<Transform>, each the instantiated sphere whose
    // GameObject carries a SelectTarget named "<containingAtom uid>:<controller name>" (the key of
    // the private fcMap). Spheres are offered only for controllers VaM would take: possess modes ->
    // possessable && (canGrabPosition || canGrabRotation); Unpossess -> already possessed. A click
    // ends in ProcessSelectDoSelect(List<SelectTarget>), which switches on `selectMode`. Possess and
    // TwoStagePossess are NOT in that switch: VaM completes them by a VR controller grab.
    public enum SelectMode
    {
        Off, FilteredTargets, Targets, Controller, ForceReceiver, ForceProducer, Rigidbody, Atom,
        Possess, TwoStagePossess, PossessAndAlign, Unpossess, AnimationRecord, ArmedForRecord,
        Teleport, FreeMove, FreeMoveMouse, SaveScreenshot, Screenshot, Custom,
        CustomWithTargetControl, CustomWithVRTargetControl
    }

    SelectMode selectMode = SelectMode.Off;
    List<UnityEngine.Transform> selectionInstances = new List<UnityEngine.Transform>();
    Dictionary<string, FreeControllerV3> fcMap = new Dictionary<string, FreeControllerV3>();
    FreeControllerV3 headPossessedController;   // what VaM itself possessed (ClearPossess releases only this)

    /// <summary>How many times the CLICK path ran -- so a test can prove the op went through VaM's
    /// own completion rather than setting `possessed` itself.</summary>
    public int Stub_DoSelectCalls;

    static bool CanTake(FreeControllerV3 fc)
    {
        return fc.possessable && (fc.canGrabPosition || fc.canGrabRotation);
    }

    void Stub_SpawnTargets(SelectMode mode)
    {
        selectMode = mode;
        selectionInstances.Clear();
        fcMap.Clear();
        foreach (var atom in Stub_Atoms.Values)
        {
            if (atom == null || atom.freeControllers == null) continue;
            foreach (var fc in atom.freeControllers)
            {
                if (fc == null) continue;
                bool offered = mode == SelectMode.Unpossess ? fc.possessed : CanTake(fc);
                if (!offered) continue;
                string name = fc.containingAtom.uid + ":" + fc.name;
                var sphere = new UnityEngine.GameObject();
                var target = new SelectTarget { selectionName = name };
                target.Stub_BindGameObject(sphere);
                sphere.Stub_AddComponent(target);
                selectionInstances.Add(sphere.transform);
                fcMap[name] = fc;
            }
        }
    }

    public void SelectModePossessAndAlign() { Stub_SpawnTargets(SelectMode.PossessAndAlign); }
    public void SelectModePossess(bool excludeHead) { Stub_SpawnTargets(SelectMode.Possess); }
    public void SelectModeTwoStagePossess() { Stub_SpawnTargets(SelectMode.TwoStagePossess); }
    public void SelectModeUnpossess() { Stub_SpawnTargets(SelectMode.Unpossess); }
    public void SelectModeOff() { selectMode = SelectMode.Off; selectionInstances.Clear(); fcMap.Clear(); }

    // IL: returns at once when the controller can grab neither position nor rotation.
    void HeadPossess(FreeControllerV3 fc)
    {
        if (!fc.canGrabPosition && !fc.canGrabRotation) return;
        headPossessedController = fc;
        fc.possessed = true;
    }

    // IL: releases only the controllers VaM itself is holding as possessed.
    void ClearPossess(FreeControllerV3 fc)
    {
        if (!ReferenceEquals(fc, headPossessedController)) return;
        headPossessedController = null;
        fc.possessed = false;
    }

    void ProcessSelectDoSelect(List<SelectTarget> targets)
    {
        Stub_DoSelectCalls++;
        var st = targets[0];
        FreeControllerV3 fc;
        switch (selectMode)
        {
            case SelectMode.PossessAndAlign:
                if (!fcMap.TryGetValue(st.selectionName, out fc)) return;
                HeadPossess(fc);                           // HeadPossess(fc, true, true, true)
                if (IsMonitorOnly) SelectModeOff(); else SelectModePossess(true);
                return;
            case SelectMode.Unpossess:
                if (!fcMap.TryGetValue(st.selectionName, out fc)) return;
                ClearPossess(fc);                          // ClearPossess(false, fc); the mode stays up
                return;
            default:
                return;
        }
    }
    // P3-02 camera surface. MonitorCenterCamera is the desktop view camera; navigationRig is the
    // rig it rides, and placement MUST go through the rig (see CameraOps.cs).
    // Settable so a test can stage a camera rig. They stay NULL by default, which is what makes the
    // op answer "MonitorCenterCamera unavailable" -- the behaviour several existing tests assert.
    public UnityEngine.Camera MonitorCenterCamera { get; set; }

    // G-017: VaM's own monitor field-of-view SETTING, modelled from Assembly-CSharp IL (2026-11-27).
    // set_monitorCameraFOV: if the value changed, store it, move the slider, SyncMonitorCameraFOV.
    // SyncMonitorCameraFOV: MonitorCenterCamera.fieldOfView = worldUIActivated ? 40 : the setting.
    // get_monitorCameraFOV: worldUIActivated ? 40 : the setting. Start sets it from
    // GlobalSceneOptions.startingMonitorCameraFOV (40); nothing persists it.
    // worldUIActivated is true while VaM's on-monitor scene browser / wizard / Hub is up.
    // The slider closes a loop (IL, re-read for the G-017 review): the setter moves
    // monitorCameraFOVSlider, and InitUI wired the slider's onValueChanged back to this setter
    // (<InitUI>b__1375_42: monitorCameraFOV = slider.value). Unity's Slider clamps to its range, so a
    // value outside the slider's prefab range comes back clamped before the setter's own Sync runs.
    float _monitorCameraFOV = 40f;
    public bool worldUIActivated { get; set; }
    public UnityEngine.UI.Slider monitorCameraFOVSlider;
    public float monitorCameraFOV
    {
        get { return worldUIActivated ? 40f : _monitorCameraFOV; }
        set
        {
            if (_monitorCameraFOV == value) return;
            _monitorCameraFOV = value;
            Stub_MonitorFovSets++;
            if (monitorCameraFOVSlider != null) monitorCameraFOVSlider.value = _monitorCameraFOV;
            SyncMonitorCameraFOV();
        }
    }
    /// <summary>Test seam: InitUI's wiring of VaM's FOV slider, clamping like Unity's.</summary>
    public UnityEngine.UI.Slider Stub_WireFovSlider(float min, float max, bool whole)
    {
        var sl = new UnityEngine.UI.Slider { minValue = min, maxValue = max, wholeNumbers = whole,
                                             Stub_ClampLikeUnity = true };
        sl.value = _monitorCameraFOV;
        sl.onValueChanged.Stub_Handler = v => monitorCameraFOV = v;
        monitorCameraFOVSlider = sl;
        return sl;
    }
    void SyncMonitorCameraFOV()
    {
        if (MonitorCenterCamera == null) return;
        float v = worldUIActivated ? 40f : _monitorCameraFOV;
        MonitorCenterCamera.fieldOfView = Stub_FovRendered != null ? Stub_FovRendered(v) : v;
    }
    /// <summary>Test seam: ActivateWorldUI/DeactivateWorldUI, which re-sync the camera.</summary>
    public void Stub_SetWorldUi(bool on) { worldUIActivated = on; SyncMonitorCameraFOV(); }
    /// <summary>Test seam: the setting's backing value, unaffected by the world UI.</summary>
    public float Stub_MonitorFovSetting { get { return _monitorCameraFOV; } }
    public int Stub_MonitorFovSets;
    /// <summary>Test seam: what the camera actually renders at for a value Sync writes (a plugin
    /// fighting the setting). Null = the value itself.</summary>
    public System.Func<float, float> Stub_FovRendered;

    // P6-05. Verified real (probe_api.ps1 -Type SuperController): F Camera hiResScreenshotCamera,
    // F Camera screenshotCamera -- VaM's own screenshot cameras, which it renders IN-PIPELINE.
    public UnityEngine.Camera hiResScreenshotCamera;
    public UnityEngine.Camera screenshotCamera;
    public bool IsMonitorOnly { get { return true; } }
    public bool isOVR;
    public bool isOpenVR;
    public UnityEngine.Transform navigationRig { get; set; }
    // Clean-capture pair: both UI modes must be available per call (user decision 2026-07-26).
    // MonitorUI is the OBSERVABLE behind them: HideMonitorUI ends in MonitorUI.gameObject.SetActive
    // (false) but early-returns silently when the UI is already hidden, so only this transform's
    // active state says whether the UI is really off screen.
    public UnityEngine.Transform MonitorUI;

    // The transform VaM slides sideways while its main HUD is open (localPosition.x =
    // offset * focusDistance), zeroing it again when the HUD hides. Public, so the camera and capture
    // ops can pin it to a canonical position instead of writing a user preference.
    public UnityEngine.Transform MonitorRig;
    public bool MainHUDAnchoredOnMonitor { get; set; }

    // G-033 F7. Verified real (IL: SuperController::focusDistance is a public FIELD, stored by
    // FocusOnController / ResetFocusPoint / ProcessMouseControl and read by
    // SetMonitorRigPositionOffset). Here so a test can prove the camera never writes it.
    public float focusDistance;

    // Faithful to the REAL implementation, read from Assembly-CSharp IL rather than guessed:
    // HideMonitorUI early-returns (doing nothing, throwing nothing) when MonitorUI is null or the
    // object is already inactive, and otherwise ends in MonitorUI.gameObject.SetActive(false).
    // That silent no-op is precisely the behaviour the plugin's hide/restore policy has to survive,
    // so the stub reproduces it instead of being an empty method.
    public void HideMonitorUI()
    {
        if (MonitorUI == null) return;
        if (!MonitorUI.gameObject.activeSelf) return;
        MonitorUI.gameObject.SetActive(false);
    }

    public void ShowMonitorUI()
    {
        if (MonitorUI == null) return;
        MonitorUI.gameObject.SetActive(true);
    }
    public delegate void OnSceneLoaded();
    public OnSceneLoaded onSceneLoadedHandlers;
    // G-027: VaM's own save fires these around GetSaveJSON/SaveJSONInternal (IL of
    // SaveInternalFinish, 2026-11-14). Same delegate type as onSceneLoadedHandlers.
    public OnSceneLoaded onBeforeSceneSaveHandlers;
    public OnSceneLoaded onSceneSavedHandlers;

    // G-028: VaM's possession SLOTS. PRIVATE in VaM (IL of ClearPossess, 2026-11-14), so private
    // here too (stub_freshness checks public members only); the bridge reads them by name through
    // reflection, and tests set them with Stub_SetPossessionSlot. headPossessedController is above.
    FreeControllerV3 leftPossessedController;
    FreeControllerV3 rightPossessedController;
    FreeControllerV3 leapLeftPossessedController;
    FreeControllerV3 leapRightPossessedController;
    FreeControllerV3 tracker1PossessedController;
    FreeControllerV3 tracker2PossessedController;
    FreeControllerV3 tracker3PossessedController;
    FreeControllerV3 tracker4PossessedController;
    FreeControllerV3 tracker5PossessedController;
    FreeControllerV3 tracker6PossessedController;
    FreeControllerV3 tracker7PossessedController;
    FreeControllerV3 tracker8PossessedController;
    public void Stub_SetPossessionSlot(string field, FreeControllerV3 fc)
    {
        System.Reflection.FieldInfo f = typeof(SuperController).GetField(field,
            System.Reflection.BindingFlags.Instance | System.Reflection.BindingFlags.NonPublic);
        if (f == null) throw new System.ArgumentException("no possession slot field " + field);
        f.SetValue(this, fc);
    }

    // ---- Task 4 (`ui activate`) --------------------------------------------------------------
    //
    // Real members verified via probe_api.ps1 -Type SuperController:
    //   M Void SetActiveUI(String)      M Void SetMainMenuTab(String)
    //   P ActiveUI activeUI             F FileBrowser fileBrowserUI
    //
    // `activeUI` is modelled as a plain STRING, not the real `ActiveUI` enum: every caller in this
    // codebase only ever compares `.ToString()` against a literal ("MainMenu"/"SelectedOptions"/
    // ...), never the enum itself, so a faithfully duplicated enum would buy nothing. Defaults to
    // "None" -- the real enum's zero value -- rather than null, so a test that never activates
    // anything still gets a `.ToString()`-safe value, matching what a freshly-started VaM reports.
    public string activeUI { get; private set; }

    public string Stub_LastActiveUI;

    public void SetActiveUI(string ui)
    {
        activeUI = ui;
        Stub_LastActiveUI = ui;
    }

    /// <summary>Test-only: stage the CURRENT `activeUI` without it counting as a call this op made
    /// -- the shape a test needs to prove `activate` reports where the caller WAS, not merely
    /// where `SetActiveUI` was last called from inside the op itself.</summary>
    public void Stub_SetActiveUIValue(string value) { activeUI = value; }

    public string Stub_LastMainMenuTab;

    /// <summary>How many times `SetMainMenuTab` was called. The re-assert loop's whole reason to
    /// exist is calling this repeatedly across several frames rather than once; a count is what
    /// lets a test tell "asserted once" and "kept re-asserting" apart -- `Stub_LastMainMenuTab`
    /// alone cannot, since nothing else in this stub ever changes it out from under a single call.</summary>
    public int Stub_MainMenuTabCalls;

    /// <summary>Verified real (probe_api.ps1 -Type SuperController): F UITabSelector
    /// mainMenuTabSelector. NULL by default here, which models "nothing readable", so tests that do
    /// not stage one keep the fixed-window re-assert behaviour.</summary>
    public UITabSelector mainMenuTabSelector;
    // P1-10. Verified real (probe_api.ps1 -Type SuperController): `M Atom GetSelectedAtom()` and
    // `M FreeControllerV3 GetSelectedController()`. Staged directly; null = nothing selected.
    public Atom Stub_SelectedAtom;
    public FreeControllerV3 Stub_SelectedController;
    public Atom GetSelectedAtom() { return Stub_SelectedAtom; }
    // P1-7, IL-modelled (2026-11-12). SelectController(fc, focus, focusFlag, alignUpDown, openUI):
    // ClearSelection, then select; `focus` moves the camera and `openUI` swaps the panel -- both are
    // recorded so a test can prove the op leaves the user's camera and panel alone.
    public bool Stub_LastSelectFocus;
    public bool Stub_LastSelectOpenUI;
    public void SelectController(FreeControllerV3 fc, bool focus, bool focusFlag, bool alignUpDown, bool openUI)
    {
        ClearSelection(false);
        Stub_LastSelectFocus = focus;
        Stub_LastSelectOpenUI = openUI;
        Stub_SelectedController = fc;
        Stub_SelectedAtom = fc != null ? fc.containingAtom : null;
    }
    public void ClearSelection(bool b) { Stub_SelectedController = null; Stub_SelectedAtom = null; }

    // P1-7. Real: `P Atom isolatedAtom`, `M Void EndIsolateEditAtom()`.
    public Atom isolatedAtom { get; set; }
    public void EndIsolateEditAtom() { isolatedAtom = null; }

    // P1-7, IL-modelled: null or same name -> no-op; otherwise the name goes through CreateUID
    // (de-duplicated with a "#N" suffix when taken) and the atom is re-keyed under it.
    public void RenameAtom(Atom atom, string name)
    {
        if (atom == null || atom.uid == name) return;
        string uid = name;
        for (int n = 2; Stub_Atoms.ContainsKey(uid); n++) uid = name + "#" + n;
        if (atom.uid != null) Stub_Atoms.Remove(atom.uid);
        atom.uid = uid;
        Stub_Atoms[uid] = atom;
    }
    public FreeControllerV3 GetSelectedController() { return Stub_SelectedController; }

    // Verified real (probe_api.ps1 -Type SuperController): P Boolean MainHUDVisible (IL: returns
    // _mainHUDVisible), M ShowMainHUDMonitor() (IL: calls ShowMainHUD). Toggle UI off leaves it false,
    // and no main-menu panel can come up until it is shown (Possession Manager session, 2026-11-12).
    bool _mainHUDVisible = true;
    public bool MainHUDVisible { get { return _mainHUDVisible; } }
    public int Stub_ShowMainHUDMonitorCalls;
    public void Stub_SetMainHUDVisible(bool v) { _mainHUDVisible = v; }
    public void ShowMainHUDMonitor() { Stub_ShowMainHUDMonitorCalls++; _mainHUDVisible = true; }

    public void SetMainMenuTab(string tab)
    {
        // Real IL: `if (mainMenuTabSelector != null) mainMenuTabSelector.SetActiveTab(tab)`.
        if (mainMenuTabSelector != null) mainMenuTabSelector.SetActiveTab(tab);
        Stub_LastMainMenuTab = tab;
        Stub_MainMenuTabCalls++;
    }

    /// <summary>VaM's own file dialog. NULL by default -- the ordinary case, no modal open -- so
    /// `ui activate`'s modal block reads `fileBrowserOpen: false` until a test stages one.</summary>
    public uFileBrowser.FileBrowser fileBrowserUI;

    /// <summary>G-023 review: VaM has FIVE FileBrowser instances (probe_api.ps1 -Type
    /// SuperController). GetMediaPathDialog -- most plugin load dialogs, Embody's "Load Profile..."
    /// among them -- drives mediaFileBrowserUI; GetDirectoryPathDialog drives directoryBrowserUI.
    /// NULL by default, like fileBrowserUI.</summary>
    public uFileBrowser.FileBrowser fileBrowserWorldUI;
    public uFileBrowser.FileBrowser templatesFileBrowserWorldUI;
    public uFileBrowser.FileBrowser mediaFileBrowserUI;
    public uFileBrowser.FileBrowser directoryBrowserUI;

    /// <summary>
    /// Test-only: stage VaM's file browser as open/closed. Real VaM opens it via `Show(...)`; the
    /// stub only needs to move the ONE thing `ui activate`'s modal block actually reads --
    /// `gameObject.activeInHierarchy`, per the design spec's "an open browser is one whose
    /// gameObject.activeInHierarchy is true" -- so it drives that directly rather than modelling
    /// Show/Hide's full behaviour. Returns the (possibly freshly-created) browser instance so a
    /// Task 8 test can drive/inspect it directly (`Stub_LastGotoDirectory`,
    /// `Stub_SetSelectedPath`, `Stub_SelectClickedCount`) without a second lookup.
    /// </summary>
    public uFileBrowser.FileBrowser Stub_ShowFileBrowser(bool open)
    {
        return Stub_ShowBrowser("fileBrowserUI", open);
    }

    /// <summary>Test-only: stage ONE of VaM's five browsers (by its real field name) open/closed.
    /// </summary>
    public uFileBrowser.FileBrowser Stub_ShowBrowser(string which, bool open)
    {
        uFileBrowser.FileBrowser fb;
        switch (which)
        {
            case "fileBrowserUI":
                if (fileBrowserUI == null) fileBrowserUI = new uFileBrowser.FileBrowser();
                fb = fileBrowserUI; break;
            case "fileBrowserWorldUI":
                if (fileBrowserWorldUI == null) fileBrowserWorldUI = new uFileBrowser.FileBrowser();
                fb = fileBrowserWorldUI; break;
            case "templatesFileBrowserWorldUI":
                if (templatesFileBrowserWorldUI == null)
                    templatesFileBrowserWorldUI = new uFileBrowser.FileBrowser();
                fb = templatesFileBrowserWorldUI; break;
            case "mediaFileBrowserUI":
                if (mediaFileBrowserUI == null) mediaFileBrowserUI = new uFileBrowser.FileBrowser();
                fb = mediaFileBrowserUI; break;
            case "directoryBrowserUI":
                if (directoryBrowserUI == null) directoryBrowserUI = new uFileBrowser.FileBrowser();
                fb = directoryBrowserUI; break;
            default:
                throw new ArgumentException("no FileBrowser field named " + which);
        }
        // Mirror ShowInternal: it activates `overlay` and `window`, NOT the component's own
        // gameObject. The component's object is left exactly as VaM leaves it -- untouched.
        fb.overlay.SetActive(open);
        fb.overlay.Stub_ActiveInHierarchy = open;
        fb.window.SetActive(open);
        fb.window.Stub_ActiveInHierarchy = open;
        return fb;
    }

    public SuperController() { activeUI = "None"; }
}

// A Person's content selector. The four Refresh* methods are the per-type catalog rebuilds a
// live content mount has to run; each is separately fallible in VaM, so each can be made to throw
// independently here.
// A clothing/hair item as VaM models it. The identity fields matter and are NOT interchangeable:
// VaM keys items by their REGISTERED uid, which for many items (notably hair) is a creator-set
// metadata uid rather than the file path a caller would naturally pass in. That mismatch is the
// reason the resolver matches on several fields instead of comparing paths.
public class DAZDynamicItem : JSONStorable
{
    public string uid { get; set; }
    public bool active { get; set; }
    // G-040 finding 3. Real: `P Boolean ready` is JSONStorableDynamic's (the real base; set in
    // OnLoadComplete); `F Boolean isDynamicRuntimeLoaded` is DAZDynamicItem's own (SyncCustomItems
    // sets it on an item made from a custom .vam).
    public bool ready { get; set; }
    public bool isDynamicRuntimeLoaded;
    public string dynamicRuntimeLoadPath;
    public string internalUid;
    public string backupId;
    public string displayName;
    public string packageUid;
    public bool startActive;
    // P3-20. BOTH RemoveAll variants skip a LOCKED item (read from the IL), and the plain one also
    // takes non-real items -- so the stub has to carry both flags or neither difference is testable.
    public bool locked;
    public bool isRealItem = true;
}

public class DAZClothingItem : DAZDynamicItem { }

public class DAZHairGroup : DAZDynamicItem { }

/// <summary>
/// One morph. Member names and kinds verified against the real assembly (probe_api), including the
/// two the sibling's version does not use: `lowerCaseResolvedDisplayName`, which VaM pre-computes so
/// filtering ~10k entries costs no allocation, and `packageUid`, which is EMPTY for a built-in morph
/// -- the distinction that decides whether the offline .var index could ever have found it.
/// </summary>
public class DAZMorph
{
    public string uid { get; set; }
    public string resolvedDisplayName { get; set; }
    public string lowerCaseResolvedDisplayName { get; set; }
    public string resolvedRegionName { get; set; }
    public float morphValue { get; set; }
    public bool isPoseControl;
    public float min;
    public float max;
    /// <summary>The registered storable. NULL until VaM registers the float param -- which is why
    /// the op reports `settable` rather than assuming a name will resolve.</summary>
    public JSONStorableFloat jsonFloat;
    public string packageUid;

    // G-041 (Cecil 2026-11-28): the DAZ name a built-in lookup (DAZMorphBank.GetBuiltInMorph) keys
    // on, and VaM's own "another morph's formula drives this one" flag, which
    // DAZMorphBank.ApplyMorphsInternal sets with SetDriven(.., source.displayName, ..).
    public string morphName;
    bool _isDriven;
    string _drivenBy;
    public bool Stub_ThrowOnIsDriven;
    public bool isDriven
    {
        get
        {
            if (Stub_ThrowOnIsDriven) throw new InvalidOperationException("isDriven failed");
            return _isDriven;
        }
    }
    public string drivenBy { get { return _drivenBy; } }
    public bool SetDriven(bool b, string by, bool syncUI)
    {
        bool changed = b != _isDriven || by != _drivenBy;
        _isDriven = b;
        _drivenBy = by;
        return changed;
    }
}

/// <summary>G-041 (Cecil 2026-11-28): VaM's per-frame morph driver. Real: MonoBehaviour with public
/// `morph1Name` and the properties `morphBank` / `morphBankAlt` / `morphBankAlt2`; its InitMorphs
/// resolves `morph1Name` with GetBuiltInMorph in that order, and it drives only while on
/// (OnEnable/OnDisable). Subclasses: FromBoneAngle, FromAverageBoneAngle, FromDistance,
/// FromLocalDistance, Random.</summary>
public class SetDAZMorph : UnityEngine.MonoBehaviour
{
    public string morph1Name;
    public DAZMorphBank morphBank { get; set; }
    public DAZMorphBank morphBankAlt { get; set; }
    public DAZMorphBank morphBankAlt2 { get; set; }
}

/// <summary>A real subclass (glute soft-body distance), named so a report of the driver's type can be
/// checked. It adds nothing the bridge reads.</summary>
public class SetDAZMorphFromLocalDistance : SetDAZMorph { }

/// <summary>G-041 (Cecil 2026-11-28): the `EyelidControl` storable. Real: JSONStorable with eight
/// public morph-name fields and a `morphBank` property; InitMorphs resolves each name with
/// GetBuiltInMorph, and UpdateWeights writes the two TopEyelidDown morphs every update and the other
/// six only while `eyelidLookMorphsEnabled` is on.</summary>
public class DAZMeshEyelidControl : JSONStorable
{
    public string LeftTopEyelidDownMorphName;
    public string RightTopEyelidDownMorphName;
    public string LeftBottomEyelidUpMorphName;
    public string RightBottomEyelidUpMorphName;
    public string LeftTopEyelidUpMorphName;
    public string RightTopEyelidUpMorphName;
    public string LeftBottomEyelidDownMorphName;
    public string RightBottomEyelidDownMorphName;
    public DAZMorphBank morphBank { get; set; }
}

/// <summary>A bank of morphs. VaM exposes `morphs` as a List&lt;DAZMorph&gt; property.</summary>
public class DAZMorphBank
{
    public System.Collections.Generic.List<DAZMorph> morphs { get; set; }

    // Verified in IL (P8-06 review C1/C2; P8-11 review I3):
    //  * a package morph imported demand-loaded (the default unless its package sets preloadMorphs --
    //    3914 of 4408 installed morph packages do not) lives in the private _unactivatedMorphs, NOT in
    //    `morphs`, with no jsonFloat;
    //  * BuildMorphsByNameAndUid fills BOTH _morphsByUid and _morphsByDisplayName from _morphs AND
    //    _unactivatedMorphs -- FIRST WINS on a name collision -- so both lookups reach it;
    //  * the lookup's DemandActivateMorph runs Init (the control) and only flags the morph: `morphs`
    //    returns _morphs raw, rebuilt only by CleanDemandActivatedMorphs -> BuildMorphsList (on a
    //    package-set change or when the morph UI is built). So a just-activated morph is NOT in
    //    `morphs` yet -- the lookup's RETURN VALUE is the only handle on it.
    // Earlier stubs moved it into `morphs` at once (kinder than VaM), so a walk "found" it in tests.
    public readonly System.Collections.Generic.List<DAZMorph> Stub_Unactivated =
        new System.Collections.Generic.List<DAZMorph>();

    DAZMorph Stub_Activate(DAZMorph m)
    {
        if (m.jsonFloat == null) m.jsonFloat = new JSONStorableFloat { name = m.resolvedDisplayName, val = 0f };
        return m;
    }

    /// <summary>VaM's CleanDemandActivatedMorphs -> BuildMorphsList: activated morphs join `morphs`.</summary>
    public void Stub_CleanDemandActivated()
    {
        if (morphs == null) morphs = new System.Collections.Generic.List<DAZMorph>();
        foreach (var m in Stub_Unactivated.ToArray())
            if (m.jsonFloat != null) { Stub_Unactivated.Remove(m); morphs.Add(m); }
    }

    // Verified real (probe_api.ps1 -Type DAZMorphBank): exact, case-SENSITIVE dictionary lookups.
    public DAZMorph GetMorphByUid(string uid)
    {
        if (uid == null) return null;
        if (morphs != null) foreach (var m in morphs) if (m != null && m.uid == uid) return m;
        foreach (var m in Stub_Unactivated) if (m.uid == uid) return Stub_Activate(m);
        return null;
    }

    public DAZMorph GetMorphByDisplayName(string name)
    {
        if (name == null) return null;
        if (morphs != null)
            foreach (var m in morphs) if (m != null && m.resolvedDisplayName == name) return m;
        foreach (var m in Stub_Unactivated) if (m.resolvedDisplayName == name) return Stub_Activate(m);
        return null;
    }

    // G-041. Real (IL): a `_builtInMorphsByName` dictionary lookup (built-in morphs only; a package
    // morph is not in it). Modelled on morphName, the DAZ name, with no package uid.
    public bool Stub_ThrowOnBuiltIn;

    public DAZMorph GetBuiltInMorph(string name)
    {
        if (Stub_ThrowOnBuiltIn) throw new InvalidOperationException("built-in lookup failed");
        if (name == null || morphs == null) return null;
        foreach (var m in morphs)
            if (m != null && m.morphName == name && string.IsNullOrEmpty(m.packageUid)) return m;
        return null;
    }
}

/// <summary>G-040 finding 1: a WindowCamera's camera storable. Real (probe 2026-11-28, base
/// JSONStorable): `F Camera cameraToControl` (its rendering camera), `P Single cameraFOV`.</summary>
public class CameraControl : JSONStorable
{
    public UnityEngine.Camera cameraToControl;
    public float cameraFOV { get; set; }
}

/// <summary>G-037 item 2: one character (skin) a Person can wear. Real fields (probe 2026-11-27):
/// displayName, UVname, isMale. The UV set is on NO storable, so this is its only route.</summary>
public class DAZCharacter
{
    public string displayName;
    public string UVname;
    public bool isMale;
}

public class DAZCharacterSelector : JSONStorable
{
    // G-037 item 2. Real: `P DAZCharacter selectedCharacter`, `P Gender gender` (getter returns
    // _gender) and the nested enum DAZCharacterSelector.Gender {None, Male, Female, Both}.
    public enum Gender { None, Male, Female, Both }
    public DAZCharacter selectedCharacter { get; set; }
    public Gender gender { get; set; }

    // ---- P3-20: VaM's own strip calls -------------------------------------------------------
    // Modelled with the SAME two conditions the real IL shows, so the tests can tell the two apart:
    // both skip `locked`; only the non-Real variant also clears items with isRealItem == false.
    //: Make one of VaM's strip calls throw. Without these the plugin's catch block was
    //: UNREACHABLE from a test, so the partial-failure report could not be exercised at all --
    //: the "a stub that models the call does not model its FAILURE" case.
    public string Stub_RemoveClothingThrows;
    public string Stub_RemoveHairThrows;

    public void RemoveAllRealClothing()
    {
        if (Stub_RemoveClothingThrows != null) throw new Exception(Stub_RemoveClothingThrows);
        if (clothingItems == null) return;
        foreach (DAZClothingItem c in clothingItems)
            if (c != null && c.isRealItem && !c.locked) c.active = false;
    }

    public void RemoveAllClothing()
    {
        if (Stub_RemoveClothingThrows != null) throw new Exception(Stub_RemoveClothingThrows);
        if (clothingItems == null) return;
        foreach (DAZClothingItem c in clothingItems)
            if (c != null && !c.locked) c.active = false;
    }

    public void RemoveAllHair()
    {
        if (Stub_RemoveHairThrows != null) throw new Exception(Stub_RemoveHairThrows);
        if (hairItems == null) return;
        foreach (DAZHairGroup h in hairItems)
            if (h != null && !h.locked) h.active = false;
    }

    // The four morph banks a Person carries. A morph can appear in more than one, which is why the
    // op dedupes by uid -- without it a caller gets the same morph several times.
    public DAZMorphBank morphBank1 { get; set; }
    public DAZMorphBank morphBank2 { get; set; }
    public DAZMorphBank morphBank3 { get; set; }
    public DAZMorphBank morphBank1OtherGender { get; set; }

    /// <summary>Register a morph in a bank, for tests. Mirrors VaM's own shape rather than a
    /// convenient one: the display name and its lowercase twin are SEPARATE fields there, so a test
    /// that set only one would not exercise the filter the plugin actually uses.</summary>
    public DAZMorph Stub_AddMorph(
        int bank, string uid, string display, string region, bool settable = true)
    {
        var m = new DAZMorph
        {
            uid = uid,
            resolvedDisplayName = display,
            lowerCaseResolvedDisplayName = display == null ? null : display.ToLowerInvariant(),
            resolvedRegionName = region,
            min = -1f,
            max = 1f,
        };
        if (settable) m.jsonFloat = new JSONStorableFloat { name = display, val = 0f };
        DAZMorphBank target;
        switch (bank)
        {
            case 2: target = morphBank2 = morphBank2 ?? new DAZMorphBank(); break;
            case 3: target = morphBank3 = morphBank3 ?? new DAZMorphBank(); break;
            case 4:
                target = morphBank1OtherGender = morphBank1OtherGender ?? new DAZMorphBank();
                break;
            default: target = morphBank1 = morphBank1 ?? new DAZMorphBank(); break;
        }
        if (target.morphs == null) target.morphs = new System.Collections.Generic.List<DAZMorph>();
        target.morphs.Add(m);
        return m;
    }

    // The catalogs the resolver searches. In VaM these are DAZClothingItem[] / DAZHairGroup[];
    // both derive from DAZDynamicItem, which is what the plugin actually reads.
    public DAZClothingItem[] clothingItems { get; set; }
    public DAZHairGroup[] hairItems { get; set; }

    /// <summary>
    /// Items that appear in the catalog only once a rebuild runs -- the whole point of the resync.
    /// Modelling this is what lets a test prove the op RE-SYNCS rather than just reads whatever was
    /// already there.
    /// </summary>
    public readonly List<DAZClothingItem> Stub_PendingClothing = new List<DAZClothingItem>();

    /// <summary>
    /// Which rebuild surfaces the pending items (1 = the first). Set it higher to model the real
    /// sequence, where content becomes visible only after the package has been re-registered and
    /// the catalog rebuilt AGAIN -- which is the case that proves the rebuild lives inside the
    /// retry rather than happening once.
    /// </summary>
    public int Stub_PendingSurfacesOnRefresh = 1;

    /// <summary>
    /// Register VaM's per-item toggle, WIRED to the item it names.
    ///
    /// Deliberately a helper rather than a GetBoolJSONParam override: the real
    /// DAZCharacterSelector INHERITS that method from JSONStorable and does not declare it, so
    /// hiding it here would have been a phantom API -- which is exactly what stub_freshness caught.
    /// Registering the toggle through one call also means a test cannot set up the bool and forget
    /// the link, and then prove something weaker than it claims.
    /// </summary>
    public void Stub_AddItemToggle(DAZDynamicItem item, bool hair)
    {
        if (item == null) return;
        Stub_BoolParams[(hair ? "hair:" : "clothing:") + item.uid] =
            new JSONStorableBool { Stub_Item = item };
    }

    /// <summary>
    /// VaM's own activation API, the native fallback when the bool param is absent. Real signature
    /// (Cecil): SetActiveClothingItem(String, Boolean, Boolean). Modelled by effect -- it flips the
    /// matching catalog item -- so a test can prove the fallback ACTUALLY activates rather than
    /// merely that it was reached.
    /// </summary>
    public void SetActiveClothingItem(string uid, bool active, bool fromRestore)
    {
        Stub_SetActive(uid, active, false);
    }

    public void SetActiveHairItem(string uid, bool active, bool fromRestore)
    {
        Stub_SetActive(uid, active, true);
    }

    void Stub_SetActive(string uid, bool active, bool hair)
    {
        DAZDynamicItem[] src = hair ? (DAZDynamicItem[])hairItems : (DAZDynamicItem[])clothingItems;
        if (src == null) return;
        foreach (DAZDynamicItem di in src)
            if (di != null && di.uid == uid) { di.active = active; return; }
    }

    public int Stub_ClothesRefreshes;
    public int Stub_HairRefreshes;
    public int Stub_MorphRefreshes;
    public string Stub_ClothesThrows;
    public string Stub_HairThrows;
    public string Stub_MorphsThrow;

    public void RefreshDynamicClothes()
    {
        if (Stub_ClothesThrows != null) throw new Exception(Stub_ClothesThrows);
        Stub_ClothesRefreshes++;
        // A rebuild is what pulls newly-indexed content into the catalog. Pending items become
        // visible here and NOWHERE else, so a test cannot pass by reading a pre-populated list.
        if (Stub_PendingClothing.Count > 0 && Stub_ClothesRefreshes >= Stub_PendingSurfacesOnRefresh)
        {
            var merged = new List<DAZClothingItem>(clothingItems ?? new DAZClothingItem[0]);
            merged.AddRange(Stub_PendingClothing);
            // A rebuild surfaces BOTH halves. Real VaM creates the catalog entry and the per-item
            // toggle in the same InitClothingItems pass, and the two are read by different callers:
            // wear_item resolves through the catalog, content-status answers out of
            // GetBoolParamNames. Modelling only the catalog made a P3-29 test fail for a reason
            // that does not exist in VaM -- the stub was missing the coupling, not the plugin.
            for (int i = 0; i < Stub_PendingClothing.Count; i++)
                Stub_AddItemToggle(Stub_PendingClothing[i], false);
            Stub_PendingClothing.Clear();
            clothingItems = merged.ToArray();
        }
    }

    public void RefreshDynamicHair()
    {
        if (Stub_HairThrows != null) throw new Exception(Stub_HairThrows);
        Stub_HairRefreshes++;
    }

    /// <summary>P8-06: package morphs that appear in a bank only once RefreshPackageMorphs runs --
    /// what a just-mounted package's .vmi files do -- so a test proves the mount REBUILDS the
    /// banks before it looks, rather than reading whatever was already there.</summary>
    public readonly List<DAZMorph> Stub_PendingMorphs = new List<DAZMorph>();

    public bool RefreshPackageMorphs()
    {
        if (Stub_MorphsThrow != null) throw new Exception(Stub_MorphsThrow);
        Stub_MorphRefreshes++;
        if (Stub_PendingMorphs.Count > 0)
        {
            // Demand-loaded, as VaM imports a package morph by default: unactivated, no control.
            morphBank1 = morphBank1 ?? new DAZMorphBank();
            foreach (var m in Stub_PendingMorphs)
            {
                m.jsonFloat = null;
                morphBank1.Stub_Unactivated.Add(m);
            }
            Stub_PendingMorphs.Clear();
        }
        return true;
    }

    public bool RefreshRuntimeMorphs()
    {
        if (Stub_MorphsThrow != null) throw new Exception(Stub_MorphsThrow);
        return true;
    }
}

namespace uFileBrowser
{
    // Task 4/8 (`ui activate`/`ui file`): VaM's own file-dialog MonoBehaviour. Real members below
    // verified via probe_api.ps1 -Type uFileBrowser.FileBrowser (Cecil, not guessed):
    //   M Void GotoDirectory(String,String,Boolean,Boolean)   M Void SelectButtonClicked()
    //   P String CurrentPath                                  P String SelectedPath
    // `gameObject.activeInHierarchy`, inherited from Component through MonoBehaviour, is what
    // Task 4's modal block reads to answer "is a modal open"; the four members above are Task 8's
    // typed adapter's original surface. No PUBLIC listing member -- the real type has none. G-023
    // added the private `cachedFiles` (VaM's complete per-directory list, read by `pick` through one
    // allowlisted reflection lookup) under its real name and visibility, plus the IL branches of
    // SelectButtonClicked / CancelButtonClicked / OnFileClick / SelectFile / Hide.
    public class FileBrowser : UnityEngine.MonoBehaviour
    {
        public string CurrentPath { get; private set; }

        /// <summary>Faithful to the real getter's IL (Cecil, 2026-11-13): `selected != null ?
        /// selected.fullPath : null`. It was an auto-property until G-023; reading it off the
        /// selected FileButton is what lets `pick` be verified by EFFECT.</summary>
        public string SelectedPath { get { return selected != null ? selected.fullPath : null; } }

        // G-023: the real public fields SelectButtonClicked / CancelButtonClicked / SelectFile
        // branch on (probe_api.ps1 + dump_method_il.ps1 -Type uFileBrowser.FileBrowser).
        public bool selectOnClick;
        public bool canCancel = true;
        public bool selectDirectory;
        public UnityEngine.UI.InputField fileEntryField;

        // Private in VaM too (Cecil: `FileButton selected` and `List<FileAndDirInfo> cachedFiles`,
        // both non-public); the op reads cachedFiles through ONE allowlisted reflection lookup, so
        // the stub keeps the same name and visibility or that lookup would test nothing.
        FileButton selected;
        List<FileAndDirInfo> cachedFiles = new List<FileAndDirInfo>();
        // Private in VaM too (IL: SyncDisplayed adds each row it SHOWS; HideButton removes one).
        HashSet<FileButton> displayedFileButtons = new HashSet<FileButton>();

        /// <summary>The real nested type is PUBLIC with a public `button` field and public
        /// Name/FullName properties (Cecil, 2026-11-13); only the list holding them is private.
        /// </summary>
        public class FileAndDirInfo
        {
            public FileButton button;
            public string Name { get; set; }
            public string FullName { get; set; }
        }

        public int Stub_CancelClickedCount;
        public int Stub_FileClickCount;

        /// <summary>What VaM's callback received, or null if it never fired. "" is the cancel.
        /// </summary>
        public string Stub_LastCallbackPath;

        /// <summary>Runs as the opener's callback does -- AFTER Hide() -- so a test can model an
        /// opener that shows the dialog again from its own callback.</summary>
        public System.Action<string> Stub_OnCallback;

        void Stub_Callback(string path)
        {
            Stub_LastCallbackPath = path;
            if (Stub_OnCallback != null) Stub_OnCallback(path);
        }

        /// <summary>The real public field; FileBrowser's .ctor IL sets it TRUE (G-023 review), so
        /// by default Hide() clears the current path.</summary>
        public bool clearCurrentPathOnHide = true;

        /// <summary>Faithful to `Hide()`'s IL: unselect, clear the path when
        /// clearCurrentPathOnHide, then deactivate overlay and window.</summary>
        public void Hide()
        {
            if (!window.activeSelf) return;
            if (selected != null) selected.Unselect();
            if (clearCurrentPathOnHide) CurrentPath = "";
            selected = null;
            overlay.SetActive(false);
            overlay.Stub_ActiveInHierarchy = false;
            window.SetActive(false);
            window.Stub_ActiveInHierarchy = false;
        }

        /// <summary>Faithful to the IL: `if (canCancel) { Hide(); callback(""); }` -- nothing else.
        /// </summary>
        public void CancelButtonClicked()
        {
            Stub_CancelClickedCount++;
            if (!canCancel) return;
            Hide();
            Stub_Callback("");
        }

        /// <summary>Faithful to the IL: a directory navigates (or is selected on a directory
        /// dialog); a file goes to SelectFile.</summary>
        public void OnFileClick(FileButton b)
        {
            Stub_FileClickCount++;
            if (b.isDir && !selectDirectory)
            {
                GotoDirectory(b.fullPath, null, false, false);
                return;
            }
            SelectFile(b);
        }

        /// <summary>Faithful to SelectFile's IL: select it, copy its label (minus .json/.vac)
        /// into the save field, and -- on a select-on-click dialog -- CONFIRM.</summary>
        void SelectFile(FileButton b)
        {
            if (!b.isDir && selectDirectory) return;
            if (selected != null) selected.Unselect();
            selected = b;
            b.Select();
            if (fileEntryField != null)
            {
                fileEntryField.text = b.text;
                if (fileEntryField.text.EndsWith(".json"))
                    fileEntryField.text = fileEntryField.text.Replace(".json", "");
                else if (fileEntryField.text.EndsWith(".vac"))
                    fileEntryField.text = fileEntryField.text.Replace(".vac", "");
            }
            if (selectOnClick) SelectButtonClicked();
        }

        /// <summary>Test-only: VaM's UpdateFileList, which makes a FileButton for EVERY file in
        /// the directory (inactive until displayed). Labels start as the file name; see
        /// Stub_HideExtensionLabels for VaM's hideExtension.</summary>
        public void Stub_SetFiles(params string[] fullPaths)
        {
            cachedFiles.Clear();
            displayedFileButtons.Clear();
            foreach (string fp in fullPaths)
            {
                string name = System.IO.Path.GetFileName(fp);
                var b = new FileButton { fullPath = fp, text = name, isDir = false };
                cachedFiles.Add(new FileAndDirInfo { button = b, Name = name, FullName = fp });
                displayedFileButtons.Add(b);   // SyncDisplayed with no filter shows every row
            }
        }

        /// <summary>Test-only: VaM's HideButton -- the row stays in cachedFiles but is no longer
        /// displayed (a hidden file, a favourites/templates/search filter, another page).</summary>
        public void Stub_HideRow(string fullPath)
        {
            foreach (var f in cachedFiles)
                if (f.button.fullPath == fullPath) displayedFileButtons.Remove(f.button);
        }

        /// <summary>Test-only: the label CreateFileButton would show after `fileRemovePrefix`
        /// and `hideExtension` (e.g. "Preset_Mia.vap" -> "Mia").</summary>
        public void Stub_SetLabel(string fullPath, string label)
        {
            foreach (var f in cachedFiles)
                if (f.button.fullPath == fullPath) f.button.text = label;
        }

        /// <summary>Test-only: CreateFileButton's `hideExtension` regex (`\.[^\.]*$` removed).
        /// </summary>
        public void Stub_HideExtensionLabels()
        {
            foreach (var f in cachedFiles)
                f.button.text = System.Text.RegularExpressions.Regex.Replace(
                    f.button.text, "\\.[^\\.]*$", "");
        }

        // WHAT `Show()` ACTUALLY ACTIVATES. `FileBrowser.ShowInternal(bool)`'s IL ends with
        // `overlay.SetActive(...)` then `window.SetActive(...)` -- it NEVER touches the
        // FileBrowser component's own gameObject. Modelling "open" as the component's gameObject
        // (which this stub did until 2026-08-21) is kinder than reality in the one way that
        // mattered: every unit test passed while the live dialog was never detected, and two live
        // runs blamed a third-party `showHandler` hook that does not exist.
        public UnityEngine.GameObject overlay = new UnityEngine.GameObject();
        public UnityEngine.GameObject window = new UnityEngine.GameObject();

        public string Stub_LastGotoDirectory;
        public int Stub_GotoDirectoryCalls;
        public int Stub_SelectClickedCount;

        /// <summary>
        /// Test-only: models `FileManager.DirectoryExists`' verdict for a `goto` path. NULL (the
        /// default) means every path exists -- an ordinary test that never cares about this
        /// distinction does not have to opt in. Per the real IL
        /// (`dump_method_il.ps1 -Type uFileBrowser.FileBrowser -Method GotoDirectory`), a path VaM's
        /// FileManager does not recognise LOGS AN ERROR AND SILENTLY RESETS `CurrentPath` to empty
        /// rather than throwing or refusing the call -- so the stub must be able to reproduce that
        /// exact failure, NOT quietly succeed on every path handed to it. A gentler stub would leave
        /// `UiFileGoto`'s mismatch check forever untested, the same reasoning that made
        /// `UIDynamicButton.onClick` fire on a non-interactable button (Task 2's own precedent: a
        /// fixture kinder than reality hides the failure the check exists for).
        /// </summary>
        public HashSet<string> Stub_KnownDirectories = null;

        /// <summary>
        /// FINAL REVIEW I5: VaM's plugin HOOK on directory navigation, faithful to the real
        /// `F GotoDirectoryHandler gotoDirectoryHandler` field (probe_api.ps1) and to the real
        /// method's FIRST branch (`ldfld gotoDirectoryHandler / brfalse / callvirt Invoke / ret`
        /// -- dump_method_il.ps1). When a plugin has registered one, VaM delegates and RETURNS
        /// WITHOUT WRITING `currentPath`, so `ui file goto`'s read-back compares against the
        /// PRE-CALL path and reports a mismatch on a navigation that may well have worked. Without
        /// this branch the stub was kinder than reality and the whole hook path was untestable --
        /// the same class of gap as `showHandler`, whose early return made the live `goto` check
        /// FAIL. Typed as the real nested delegate rather than an Action so the shape is faithful
        /// too.
        /// </summary>
        public delegate void GotoDirectoryHandler(string path, string packageFilter,
                                                   bool useFlatten,
                                                   bool includeRegularDirsInFlatten);

        public GotoDirectoryHandler gotoDirectoryHandler;

        /// <summary>G-025 test helper: one of the dialog's SHORTCUT buttons (packages, favourites),
        /// on screen under the dialog, as VaM's SetShortCuts builds them (ShortCutButton.Set).
        /// </summary>
        public ShortCutButton Stub_AddShortCut(string text, string package, string fullPath)
        {
            var b = new ShortCutButton { text = text, package = package, fullPath = fullPath };
            b.Stub_Browser = this;
            b.gameObject.Stub_ActiveInHierarchy = true;
            Stub_Children.Add(b);
            return b;
        }

        /// <summary>Faithful to the real four-argument shape (path, packageFilter, useFlatten,
        /// includeRegularDirsInFlatten); the stub only needs to move CurrentPath the way ordinary
        /// plain-directory navigation does -- the package-filter/flatten machinery backs the
        /// Hub-package browse mode, which `ui file goto` never sets.</summary>
        public void GotoDirectory(string path, string packageFilter, bool useFlatten,
                                   bool includeRegularDirsInFlatten)
        {
            Stub_LastGotoDirectory = path;
            Stub_GotoDirectoryCalls++;
            // The real method's first branch: delegate and return, currentPath UNTOUCHED.
            if (gotoDirectoryHandler != null)
            {
                gotoDirectoryHandler(path, packageFilter, useFlatten, includeRegularDirsInFlatten);
                return;
            }
            bool exists = string.IsNullOrEmpty(path)
                || Stub_KnownDirectories == null
                || Stub_KnownDirectories.Contains(path);
            CurrentPath = exists ? path : "";
            // G-023 review: the real method sets `selected = null` and rebuilds cachedFiles for the
            // new directory (UpdateFileList), and clears the name field on a directory dialog.
            if (selected != null) selected.Unselect();
            selected = null;
            cachedFiles.Clear();
            displayedFileButtons.Clear();
            if (selectDirectory && fileEntryField != null) fileEntryField.text = "";
        }

        /// <summary>
        /// FINAL REVIEW I6: whether confirming HIDES the dialog. Faithful to the real
        /// `SelectButtonClicked` IL, which calls `FileBrowser::Hide` on the branches where
        /// `_keepOpen` is false and leaves the dialog up otherwise. Defaults to true (VaM's
        /// ordinary behaviour); a stub that never hid could not tell "the confirm completed the
        /// flow" from "the click did nothing", which is exactly what `browserClosed` reports.
        /// </summary>
        public bool Stub_HideOnSelect = true;

        public void SelectButtonClicked()
        {
            Stub_SelectClickedCount++;
            // G-023: the real IL's three branches, in its order. Before G-023 this always hid,
            // which is kinder than VaM: a save dialog with an empty name field does NOTHING.
            if (!selectOnClick && fileEntryField != null)
            {
                if (!string.IsNullOrEmpty(fileEntryField.text))
                {
                    // VaM's `slash` is Path.DirectorySeparatorChar (set in Awake).
                    string target = CurrentPath + System.IO.Path.DirectorySeparatorChar
                        + fileEntryField.text;
                    if (Stub_HideOnSelect) Hide();
                    Stub_Callback(target);
                    return;
                }
                if (selectDirectory)
                {
                    string dir = CurrentPath;
                    Hide();
                    Stub_Callback(dir);
                }
                return;
            }
            if (selected != null && selected.isDir == selectDirectory)
            {
                string path = selected.fullPath;
                if (Stub_HideOnSelect) Hide();
                Stub_Callback(path);
            }
        }

        /// <summary>Test-only: stage the path the dialog's own (unscraped, virtualised) file-row
        /// click would have recorded, so a test can confirm `select` without driving a row.</summary>
        public void Stub_SetSelectedPath(string path)
        {
            selected = new FileButton { fullPath = path, text = System.IO.Path.GetFileName(path) };
        }
    }
    /// <summary>G-025: VaM's shortcut button (probe_api, 2026-11-14): public text / package /
    /// packageFilter / flatten / includeRegularDirsInFlatten / fullPath, and OnClick(). Real IL:
    /// OnClick -> fileBrowser.OnShortCutClick(id) -> GotoDirectory(DeterminePathToGoTo(fullPath),
    /// packageFilter, flatten, includeRegularDirsInFlatten); the stub goes straight to
    /// GotoDirectory with the same arguments (DeterminePathToGoTo is identity for these paths).
    /// </summary>
    public class ShortCutButton : UnityEngine.MonoBehaviour
    {
        public string text;
        public string package;
        public string packageFilter;
        public bool flatten;
        public bool includeRegularDirsInFlatten;
        public string fullPath;
        public FileBrowser Stub_Browser;
        public int Stub_ClickCount;
        public void OnClick()
        {
            Stub_ClickCount++;
            if (Stub_Browser != null)
                Stub_Browser.GotoDirectory(fullPath, packageFilter, flatten, includeRegularDirsInFlatten);
        }
    }

    /// <summary>G-023: VaM's file-row component. Real public fields (probe_api.ps1 -Type
    /// uFileBrowser.FileButton): text (the label), fullPath, isDir; Select()/Unselect().</summary>
    public class FileButton : UnityEngine.MonoBehaviour
    {
        public string text;
        public string fullPath;
        public bool isDir;
        public bool Stub_Selected;
        public void Select() { Stub_Selected = true; }
        public void Unselect() { Stub_Selected = false; }
    }
}

namespace MVR.FileManagement
{
    public class VarPackage
    {
        public bool forceRefresh { get; set; }

        // P05-4 (k): the frame RegisterPackage registered it at; -1 for a package a test installed
        // directly (Stub_Install), whose entries are exactly what the test staged.
        public int Stub_RegisteredFrame = -1;

        /// <summary>
        /// NOT a plain flag, and modelling it as one hid a Tier-0 violation. Faithful to
        /// Assembly-CSharp IL: assigning it DELETES or WRITES a ".disabled" marker FILE and then
        /// calls <c>FileManager.Refresh()</c> -- which unregisters every package outside
        /// AddonPackages. Reproducing that here is what lets a test prove, by effect, that the op
        /// leaves a user's disabled package alone instead of silently re-enabling it on disk.
        /// </summary>
        public bool Enabled
        {
            get { return _enabled; }
            set
            {
                if (_enabled == value) return;
                _enabled = value;
                string marker = Path + ".disabled";
                if (FileManager.Stub_Files.Contains(marker))
                {
                    if (_enabled)
                    {
                        FileManager.Stub_Files.Remove(marker);
                        FileManager.Refresh();
                    }
                }
                else if (!_enabled)
                {
                    FileManager.Stub_Files.Add(marker);
                    FileManager.Refresh();
                }
            }
        }

        bool _enabled;

        /// <summary>
        /// Adopt an enabled state WITHOUT the disk write. Registration reads the marker to decide
        /// whether a package is enabled; it does not create or remove one. Only an explicit
        /// assignment to <see cref="Enabled"/> writes. Keeping those distinct is what makes the
        /// Tier-0 test meaningful -- otherwise merely indexing a package would delete the marker
        /// and every run would look like a violation.
        /// </summary>
        public void Stub_InitEnabled(bool value) { _enabled = value; }

        public string Uid { get; set; }
        public string Path { get; set; }
        /// <summary>Real (probe_api): true for an UNPACKED package folder; Scan reads it with
        /// Directory.GetFiles once, so its list can go stale.</summary>
        public bool IsSimulated { get; set; }
        /// <summary>Real (probe_api; IL: Scan sets it from FileInfo.LastWriteTime of the .var).</summary>
        public DateTime LastWriteTime { get; set; }
        // List<VarFileEntry>, as in VaM. The COUNT is the index signal a mount is judged by; an
        // entry's InternalSlashPath says whether the package holds an item at all (B1). An entry a
        // test stages without a path (Stub_Install's anonymous ones) reads as "unknown".
        public List<VarFileEntry> FileEntries { get; set; }
    }

    /// <summary>Real members (probe_api -Type FileEntry): Uid, UidLowerInvariant, Path, ...</summary>
    public class FileEntry
    {
        public string Uid { get; set; }
        public string UidLowerInvariant { get; set; }
    }

    /// <summary>Real members (probe_api -Type VarFileEntry): InternalPath, InternalSlashPath --
    /// the file's path INSIDE the .var, forward slashes.</summary>
    public class VarFileEntry : FileEntry
    {
        public string InternalSlashPath
        {
            get
            {
                if (Stub_Throws) throw new System.InvalidOperationException("stub: entry unreadable");
                return _internalSlashPath;
            }
            set { _internalSlashPath = value; }
        }
        string _internalSlashPath;
        /// <summary>Seam: reading this entry throws (an unreadable list must read as unknown).</summary>
        public bool Stub_Throws;
    }

    /// <summary>
    /// VaM's package index, modelled behaviourally rather than as empty methods, because the two
    /// behaviours below are the entire reason P3-03 is shaped the way it is.
    ///
    /// 1. <c>Refresh()</c> RESCANS ONLY <c>PackageFolder</c> (AddonPackages) and UNREGISTERS every
    ///    registered package whose Path it did not just find there. Read from Assembly-CSharp IL:
    ///    it builds the scanned-path set from GetDirectories/GetFiles(packageFolder, "*.var"), then
    ///    walks packagesByPath.Values and calls UnregisterPackage on each miss. An on-demand mount
    ///    lives OUTSIDE that folder, so a refresh silently destroys it. Reproducing the drop here
    ///    means the "never refresh on the mount path" rule is provable BY EFFECT -- a test does not
    ///    have to assert on a call counter and hope that is the same thing.
    ///
    /// 2. <c>RegisterPackage(path)</c> builds FileEntries only while the package is Enabled at that
    ///    instant, and refuses a uid that is already registered. Together those produce VaM's
    ///    nastiest content failure: a package registered while disabled is registered-but-EMPTY,
    ///    flipping Enabled afterwards never backfills it, and the duplicate guard blocks a plain
    ///    re-add -- so every lookup inside it misses while every flag says it is fine.
    ///
    /// It is NON-public exactly as in VaM, so the plugin's reflection lookup is exercised for real.
    /// </summary>
    public static class FileManager
    {
        public static string PackageFolder = "AddonPackages";

        /// Scene JSON, keyed by the path load_scene was given. Real VaM resolves a package-addressed
        /// or plain path and returns the file's text; the unit tier stages the CONTENT so the
        /// verify step can be tested without a VaM install. Missing key -> throws, which is what a
        /// real unreadable path does and what the op must survive.
        /// Separate from `Stub_Files`, which is the EXISTENCE set `FileExists` consults: a file can
        /// exist without this tier caring about its bytes, and scene JSON is the one case that
        /// needs content.
        public static readonly Dictionary<string, string> Stub_FileText =
            new Dictionary<string, string>();

        /// <summary>Test seam: called on every ReadAllText (e.g. to make a read cost stub time by
        /// advancing Time.frameCount). Null in production stubs; reset per test.</summary>
        public static Action<string> Stub_OnReadAllText;

        public static string ReadAllText(string path)
        {
            if (Stub_OnReadAllText != null) Stub_OnReadAllText(path);
            string text;
            if (Stub_FileText.TryGetValue(path, out text)) return text;
            throw new Exception("no such file: " + path);
        }

        /// <summary>
        /// When VaM last rebuilt the package index. Real: a public static DateTime that
        /// <c>Refresh()</c> sets as its FINAL act (IL-confirmed), which is what makes it a usable
        /// record of "did a refresh land in this window". Moved by the stub's Refresh for the same
        /// reason, so a test can observe the same before/after relationship a caller would.
        /// </summary>
        public static DateTime lastPackageRefreshTime { get; set; }

        static readonly Dictionary<string, VarPackage> Stub_ByUid =
            new Dictionary<string, VarPackage>();

        /// <summary>Paths a Refresh() would find in AddonPackages. Anything else gets dropped.</summary>
        public static readonly HashSet<string> Stub_ScannedPaths = new HashSet<string>();

        /// <summary>Entries a fresh enabled registration yields; 0 models a package with no content.</summary>
        public static int Stub_EntriesOnRegister = 4;

        /// <summary>
        /// Whether a freshly registered package comes back ENABLED. Hardcoding this to true (as the
        /// first cut did) made the plugin's re-enable-after-recovery branch permanently unreachable
        /// -- the stub baked in the opposite of the belief that branch exists to handle, so the
        /// suite could never test it either way. A package's enabled state comes from VaM's user
        /// prefs, so a re-registered package genuinely can come back disabled; that is the whole
        /// disabled-package case this task is about.
        /// </summary>
        public static bool Stub_EnabledOnRegister = true;

        public static int Stub_RefreshCount;

        /// <summary>
        /// Frame at which a registered package's entries actually MATERIALISE. Models the real
        /// asynchrony: VPB registers through a Harmony scan-filter hook that has not finished when
        /// the call returns, so a package can be registered-but-empty for several frames and then
        /// fill in. 0 means immediately, which is the ordinary case.
        /// </summary>
        public static int Stub_EntriesArriveAtFrame;

        /// <summary>
        /// P05-4 (k), audit 05 I7 k: FAITHFUL BY DEFAULT. A registration's entries arrive this many
        /// frames AFTER that registration (VaM coalesces the package-index refresh, so on-demand
        /// activation is multi-frame). It used to be 0 -- entries materialised in the same call --
        /// which made the "is missing" race the plugin's coroutines exist for opt-in only.
        /// Stub_EntriesArriveAtFrame, when set, still overrides with an absolute frame.
        /// </summary>
        public static int Stub_EntryDelayFrames = DefaultEntryDelayFrames;
        public const int DefaultEntryDelayFrames = 2;

        /// <summary>
        /// Make UnregisterPackage a NO-OP, so the "it did not actually take" branch is reachable.
        /// </summary>
        /// <remarks>
        /// A SEAM, added because a mutation survived without it: the op verifies its own unregister
        /// by re-reading the index, and a stub whose unregister always succeeds makes that check
        /// untestable -- the branch exists but nothing can enter it. A stub kinder than reality
        /// hides exactly the failure the check is for. Real causes: VaM holding the package through
        /// another reference, or a VPB hook re-registering it.
        /// </remarks>
        public static bool Stub_UnregisterIsNoOp;

        public static void Stub_Reset()
        {
            Stub_ByUid.Clear();
            Stub_ScannedPaths.Clear();
            Stub_Files.Clear();
            Stub_EntriesOnRegister = 4;
            Stub_EnabledOnRegister = true;
            Stub_RefreshCount = 0;
            Stub_EntriesArriveAtFrame = 0;
            Stub_EntryDelayFrames = DefaultEntryDelayFrames;
            Stub_UnregisterIsNoOp = false;
            PackageFolder = "AddonPackages";
        }

        /// <summary>Put a package into the index directly, in whatever state a test needs.</summary>
        public static VarPackage Stub_Install(string uid, string path, bool enabled, int entries)
        {
            Stub_Files.Add(path);
            var vp = new VarPackage
            {
                Uid = uid,
                Path = path,
                FileEntries = new List<VarFileEntry>(),
            };
            // ADOPT, do not write: registration reads the marker, it never creates or removes one.
            vp.Stub_InitEnabled(enabled);
            for (int i = 0; i < entries; i++) vp.FileEntries.Add(new VarFileEntry());
            Stub_ByUid[uid] = vp;
            return vp;
        }

        /// <summary>A file entry with a known path inside its package.</summary>
        public static VarFileEntry Stub_Entry(string internalSlashPath)
        {
            return new VarFileEntry { InternalSlashPath = internalSlashPath };
        }

        /// <summary>
        /// Files VaM's FileManager can see. Used for the ".disabled" marker and for the
        /// existence-check before a destructive re-register, so both are testable by EFFECT.
        /// </summary>
        public static readonly HashSet<string> Stub_Files = new HashSet<string>();

        public static bool FileExists(string path, bool onlyCheckOriginal, bool restrictPath)
        {
            // A file whose TEXT a test staged exists too: real VaM cannot read a file it cannot find.
            return path != null && (Stub_Files.Contains(path) || Stub_FileText.ContainsKey(path));
        }

        /// <summary>The group's newest version (VarPackageGroup.NewestPackage), or with
        /// <paramref name="enabledOnly"/> its NewestEnabledPackage.</summary>
        static VarPackage Stub_Newest(string group, bool enabledOnly)
        {
            VarPackage best = null;
            int bestVer = -1;
            foreach (KeyValuePair<string, VarPackage> kv in Stub_ByUid)
            {
                if (!kv.Key.StartsWith(group + ".")) continue;
                int ver;
                if (!int.TryParse(kv.Key.Substring(group.Length + 1), out ver)) continue;
                if (enabledOnly && !kv.Value.Enabled) continue;
                if (ver > bestVer) { bestVer = ver; best = kv.Value; }
            }
            return best;
        }

        /// <summary>
        /// VaM's NormalizeID -> NormalizeCommon (IL, 2026-11-24), which scene load runs every
        /// declared clothing/hair id through: "SELF:" is dropped (no current package in the stub);
        /// "Group.latest:" becomes the NEWEST ENABLED version; a concrete "Group.N:" whose package
        /// is missing or disabled becomes the newest enabled one too. ".minN:" is NOT modelled
        /// (GetClosestMatchingPackageVersion's flags are not visible in the IL read), so the
        /// resolver's ".minN" branch has no offline test -- it is VaM's own call either way.
        /// </summary>
        public static string NormalizeID(string id)
        {
            if (id == null) return null;
            if (id.StartsWith("SELF:")) return id.Replace("SELF:", "");
            int sep = id.IndexOf(':');
            if (sep <= 0) return id;
            string pkg = id.Substring(0, sep);
            string[] parts = pkg.Split('.');
            if (parts.Length != 3) return id;
            string group = parts[0] + "." + parts[1];
            int ver;
            if (parts[2] == "latest")
            {
                VarPackage newest = Stub_Newest(group, true);
                return newest == null ? id : newest.Uid + id.Substring(sep);
            }
            if (!int.TryParse(parts[2], out ver)) return id;
            VarPackage named;
            if (Stub_ByUid.TryGetValue(pkg, out named) && named.Enabled) return id;
            VarPackage enabled = Stub_Newest(group, true);
            return enabled == null ? id : enabled.Uid + id.Substring(sep);
        }

        public static VarPackage GetPackage(string uid)
        {
            VarPackage vp;
            // As VaM's own (IL, 2026-11-24): "Creator.Pack.latest" is the group's NewestPackage,
            // enabled or not. Resolved to its uid, then the ordinary path (deferred entries too).
            if (uid != null && uid.EndsWith(".latest"))
            {
                VarPackage newest = Stub_Newest(uid.Substring(0, uid.Length - ".latest".Length), false);
                if (newest == null) return null;
                uid = newest.Uid;
            }
            if (uid == null || !Stub_ByUid.TryGetValue(uid, out vp)) return null;
            // Deferred entries materialise on their own once the frame arrives -- nothing the
            // plugin does causes it, which is the point: it has to WAIT, not re-ask harder.
            int arriveAt = Stub_EntriesArriveAtFrame > 0
                ? Stub_EntriesArriveAtFrame
                : vp.Stub_RegisteredFrame + Stub_EntryDelayFrames;
            if (vp.Stub_RegisteredFrame >= 0
                && UnityEngine.Time.frameCount >= arriveAt
                && vp.Enabled && vp.FileEntries != null && vp.FileEntries.Count == 0)
            {
                for (int i = 0; i < Stub_EntriesOnRegister; i++) vp.FileEntries.Add(new VarFileEntry());
            }
            return vp;
        }

        public static List<VarPackage> GetPackages() { return new List<VarPackage>(Stub_ByUid.Values); }

        public static void UnregisterPackage(VarPackage package)
        {
            if (package == null || package.Uid == null) return;
            if (Stub_UnregisterIsNoOp) return;
            Stub_ByUid.Remove(package.Uid);
        }

        public static void Refresh()
        {
            Stub_RefreshCount++;
            lastPackageRefreshTime = DateTime.UtcNow;
            var drop = new List<VarPackage>();
            foreach (VarPackage vp in Stub_ByUid.Values)
                if (vp.Path == null || !Stub_ScannedPaths.Contains(vp.Path)) drop.Add(vp);
            foreach (VarPackage vp in drop) UnregisterPackage(vp);
        }

        // NON-public, as in VaM: reached only by reflection. Derives the uid from the file name the
        // way VaM does, refuses a duplicate uid, and populates entries only while enabled.
        static VarPackage RegisterPackage(string path)
        {
            if (string.IsNullOrEmpty(path)) return null;
            string name = path;
            int slash = name.LastIndexOfAny(new char[] { '/', '\\' });
            if (slash >= 0) name = name.Substring(slash + 1);
            if (name.EndsWith(".var")) name = name.Substring(0, name.Length - 4);
            if (Stub_ByUid.ContainsKey(name)) return null;   // duplicate-uid guard
            // Entries land only while ENABLED, exactly as VaM does it -- a package that comes
            // back disabled is registered-but-empty, which is the failure the recovery handles.
            // A package is enabled unless the user's marker says otherwise -- read from disk, the
            // way VaM decides it, rather than assumed.
            bool enabled = Stub_EnabledOnRegister && !Stub_Files.Contains(path + ".disabled");
            bool deferred = Stub_EntriesArriveAtFrame > 0 || Stub_EntryDelayFrames > 0;
            int entries = (deferred || !enabled) ? 0 : Stub_EntriesOnRegister;
            VarPackage vp = Stub_Install(name, path, enabled, entries);
            vp.Stub_RegisteredFrame = UnityEngine.Time.frameCount;   // the deferral counts from HERE
            return vp;
        }
    }
}

// `ui tree`'s widget family, half B: VaM's OWN UI wrapper classes (Assembly-CSharp), global
// namespace like Atom/JSONStorable above them. These are DISTINCT from the UnityEngine.UI
// components they wrap: `UIDynamicButton.button.interactable` is Unity's, `UIDynamicButton.label`
// is VaM's own convenience string, and `ui tree` reads both. Declared minimally -- only the members
// UiTree/UiLabelOf/UiRow/UiValueOf actually touch -- and every one of them is verified against the
// real assemblies by stub_freshness (scripts/stub_freshness.py's VAM_TYPES), so a phantom member
// here fails CI rather than shipping.
public class UIDynamic : UnityEngine.MonoBehaviour
{
    // No members of its own: every UIDynamic* subclass below is reached through its OWN fields, and
    // `Resources.FindObjectsOfTypeAll<UIDynamic>()` needs this only as the common base to scan for.
    // Real Unity also exposes `height` here, unused by this task and left undeclared.
}

public class UIDynamicButton : UIDynamic
{
    public string label;
    public UnityEngine.UI.Button button;
    public UnityEngine.UI.Text buttonText;
}

public class UIDynamicToggle : UIDynamic
{
    public string label;
    public UnityEngine.UI.Toggle toggle;
}

// P0-7: VaM's preferences singleton, reduced to the SECURITY toggles the bridge refuses to touch.
// Names are VaM's own (probe_api, 2026-11-12); stub_freshness checks they still exist.
// Refusal audit 2b. Real (Cecil): `VRWebBrowser : JSONStorable`, the storable "BrowserGUI" of a
// WebBrowser or WebPanel atom; its address is the registered JSONStorableUrl "url", whose callback
// (SyncUrl) applies enableWebBrowser and the domain whitelist. Tests register that param.
public class VRWebBrowser : JSONStorable
{
}

public class UserPreferences : UnityEngine.MonoBehaviour
{
    public static UserPreferences singleton;
    // The real setters (IL, refusal audit 6c): set the field, sync both toggles, SavePreferences.
    public int Stub_SaveCount;
    public bool Stub_IgnoreSets;   // a setter that did not take
    // VaM's REAL access (Cecil): allowPluginsNetworkAccess has a public getter and a PRIVATE setter,
    // and its two toggles are PRIVATE fields. The bridge touches none of them but the getter. The
    // terms toggle and the terms/settings accepted button are public fields.
    public UnityEngine.UI.Toggle termsOfUseAcceptedToggle;
    public UnityEngine.UI.Button termsAndSettingsAcceptedButton;
    /// <summary>A test's way to set the value VaM's own (private) setter would: the user's click.</summary>
    public void Stub_UserSetsAllowPluginsNetworkAccess(bool value) { allowPluginsNetworkAccess = value; }
    // Real (Cecil, refusal audit 2b): `M Boolean CheckWhitelistDomain(String)`. IL: true when
    // non-whitelisted domains are allowed or the url is about:blank; else whether
    // ExtractTopDomain(url) is in whitelistDomains (whitelist_domains.json "sites"). PORTED, not
    // modelled: the review of 2b found the real matcher is spoofable, so the tests must run it.
    public readonly System.Collections.Generic.HashSet<string> Stub_WhitelistDomains =
        new System.Collections.Generic.HashSet<string>();
    public bool CheckWhitelistDomain(string url)
    {
        if (url == null) return false;
        if (_allowNonWhitelistDomains) return true;
        if (url == "about:blank") return true;
        return Stub_WhitelistDomains.Contains(Stub_ExtractTopDomain(url));
    }
    /// <summary>UserPreferences.ExtractTopDomain, from its IL (2026-11-19): strip a lowercase
    /// "https://" then "http://", strip "/.*", then the FIRST match of \.([^\.]+\.[^\.]+)'s group,
    /// or the stripped text when nothing matches.</summary>
    public static string Stub_ExtractTopDomain(string url)
    {
        string s = System.Text.RegularExpressions.Regex.Replace(url, "^https://", string.Empty);
        s = System.Text.RegularExpressions.Regex.Replace(s, "^http://", string.Empty);
        s = System.Text.RegularExpressions.Regex.Replace(s, "/.*", string.Empty);
        var m = System.Text.RegularExpressions.Regex.Match(s, @"\.([^\.]+\.[^\.]+)");
        return m.Success ? m.Groups[1].Value : s;
    }
    bool _enableWebBrowser;
    public bool enableWebBrowser { get { return _enableWebBrowser; } set { if (Stub_IgnoreSets || _enableWebBrowser == value) return; _enableWebBrowser = value; Stub_SaveCount++; } }
    bool _allowNonWhitelistDomains;
    public bool allowNonWhitelistDomains { get { return _allowNonWhitelistDomains; } set { if (Stub_IgnoreSets || _allowNonWhitelistDomains == value) return; _allowNonWhitelistDomains = value; Stub_SaveCount++; } }
    bool _enableWebBrowserProfile;
    public bool enableWebBrowserProfile { get { return _enableWebBrowserProfile; } set { if (Stub_IgnoreSets || _enableWebBrowserProfile == value) return; _enableWebBrowserProfile = value; Stub_SaveCount++; } }
    bool _enableWebMisc;
    public bool enableWebMisc { get { return _enableWebMisc; } set { if (Stub_IgnoreSets || _enableWebMisc == value) return; _enableWebMisc = value; Stub_SaveCount++; } }
    bool _enableHub;
    public bool enableHub { get { return _enableHub; } set { if (Stub_IgnoreSets || _enableHub == value) return; _enableHub = value; Stub_SaveCount++; } }
    bool _enableHubDownloader;
    public bool enableHubDownloader { get { return _enableHubDownloader; } set { if (Stub_IgnoreSets || _enableHubDownloader == value) return; _enableHubDownloader = value; Stub_SaveCount++; } }
    bool _enablePlugins;
    public bool enablePlugins { get { return _enablePlugins; } set { if (Stub_IgnoreSets || _enablePlugins == value) return; _enablePlugins = value; Stub_SaveCount++; } }
    bool _allowPluginsNetworkAccess;
    public bool allowPluginsNetworkAccess { get { return _allowPluginsNetworkAccess; } private set { if (Stub_IgnoreSets || _allowPluginsNetworkAccess == value) return; _allowPluginsNetworkAccess = value; Stub_SaveCount++; } }
    bool _alwaysAllowPluginsDownloadedFromHub;
    public bool alwaysAllowPluginsDownloadedFromHub { get { return _alwaysAllowPluginsDownloadedFromHub; } set { if (Stub_IgnoreSets || _alwaysAllowPluginsDownloadedFromHub == value) return; _alwaysAllowPluginsDownloadedFromHub = value; Stub_SaveCount++; } }
    public UnityEngine.UI.Toggle enableWebBrowserToggle;
    public UnityEngine.UI.Toggle enableWebBrowserToggleAlt;
    public UnityEngine.UI.Toggle allowNonWhitelistDomainsToggle;
    public UnityEngine.UI.Toggle allowNonWhitelistDomainsToggleAlt;
    public UnityEngine.UI.Toggle allowNonWhitelistDomainsToggleAlt2;
    public UnityEngine.UI.Toggle allowNonWhitelistDomainsToggleAlt3;
    public UnityEngine.UI.Toggle enableWebBrowserProfileToggle;
    public UnityEngine.UI.Toggle enableWebBrowserProfileToggleAlt;
    public UnityEngine.UI.Toggle enableWebMiscToggle;
    public UnityEngine.UI.Toggle enableWebMiscToggleAlt;
    public UnityEngine.UI.Toggle enableHubToggle;
    public UnityEngine.UI.Toggle enableHubToggleAlt;
    public UnityEngine.UI.Toggle enableHubDownloaderToggle;
    public UnityEngine.UI.Toggle enableHubDownloaderToggleAlt;
    public UnityEngine.UI.Toggle enablePluginsToggle;
    public UnityEngine.UI.Toggle enablePluginsToggleAlt;
    public UnityEngine.UI.Toggle alwaysAllowPluginsDownloadedFromHubToggle;
    public UnityEngine.UI.Toggle alwaysAllowPluginsDownloadedFromHubToggleAlt;
}

public class UIDynamicSlider : UIDynamic
{
    public string label;
    public UnityEngine.UI.Slider slider;
}

public class UIDynamicTextField : UIDynamic
{
    // Real UIDynamicTextField has no separate `label` -- `text` IS both the identity and the
    // content, so `ui tree` uses it for both.
    public string text;
}

public class UIDynamicPopup : UIDynamic
{
    public string label;

    // Task 7 (`ui set`): the WIDGET fallback route when no backing chooser storable resolves.
    // Real UIDynamicPopup wraps exactly this field (probe_api.ps1 -Type UIDynamicPopup) -- `popup`
    // is VaM's own control, and `currentValue` (below) is its own real setter, so writing through
    // it is wrapping VaM, not reimplementing a popup.
    public UIPopup popup;
}

public class UIDynamicColorPicker : UIDynamic
{
    public string label;

    // Task 7 (`ui set`): the WIDGET fallback route when no backing JSONStorableColor resolves.
    // Real field, verified the same way as UIDynamicPopup.popup above.
    public HSVColorPicker colorPicker;
}

/// <summary>
/// VaM's own popup control (real type, verified: probe_api.ps1 -Type UIPopup). Declared minimally --
/// `currentValue`, the property `ui set`'s widget-fallback route writes through, plus `topButton`
/// (P4-27 item 4: real field `F Button topButton`, verified the same way -- declared so
/// UiInteractableTests.cs can pin the DELIBERATE decision not to read it; see UiOps.cs's
/// UiInteractable comment for why).
/// </summary>
public class UIPopup : UnityEngine.MonoBehaviour
{
    public UnityEngine.UI.Button topButton;

    // P1-6 (c), all real members (probe_api.ps1 -Type UIPopup): `F Text labelText`, `P String label`
    // (IL: labelText != null ? labelText.text : null -- and VaM's own preference popups leave
    // labelText NULL, live 2026-11-12, captioning themselves with a plain child "Text" instead),
    // `P String[] popupValues`, `F OnValueChange onValueChangeHandlers`.
    public UnityEngine.UI.Text labelText;
    public string label { get { return labelText != null ? labelText.text : null; } }
    public string[] popupValues { get; set; }

    public delegate void OnValueChange(string value);
    public OnValueChange onValueChangeHandlers;

    // G-021, all real (probe_api.ps1 -Type UIPopup): `F Boolean alwaysOpen`, `F OnOpenPopup
    // onOpenPopupHandlers`, `P Boolean visible`. set_visible's IL (2026-11-13): return if unchanged;
    // store; force TRUE when alwaysOpen; on open fire onOpenPopupHandlers (how a plugin fills the
    // list), then highlight + MakeVisible; on close MakeInvisible. Modelled with the alwaysOpen
    // override, so a "close" that VaM silently ignores is visible to a test.
    public bool alwaysOpen;
    public delegate void OnOpenPopup();
    public OnOpenPopup onOpenPopupHandlers;
    // G-021 review: `F RectTransform popupPanel` (a Transform here; only its gameObject is read) is
    // what MakeVisible/MakeInvisible switch, so it -- not the flag -- says whether the list is on
    // screen. `P String[] displayPopupValues`: what a chooser-backed popup SHOWS (SyncPopup sets
    // useDifferentDisplayValues), index-aligned with popupValues.
    public UnityEngine.Transform popupPanel;
    public string[] displayPopupValues { get; set; }
    bool _visible;
    public bool visible
    {
        get { return _visible; }
        set
        {
            if (_visible == value) return;
            _visible = value;
            if (alwaysOpen) _visible = true;
            if (_visible)
            {
                // IL order: the flag is already stored, THEN the plugin's handler runs, THEN
                // MakeVisible. A throwing handler leaves the flag true with no panel on screen.
                if (onOpenPopupHandlers != null) onOpenPopupHandlers();
                Stub_SetPanel(true);
            }
            else Stub_SetPanel(false);
        }
    }

    void Stub_SetPanel(bool on)
    {
        if (popupPanel == null) return;   // MakeVisible no-ops without a panel
        popupPanel.gameObject.SetActive(on);
        popupPanel.gameObject.Stub_ActiveInHierarchy = on;
    }

    // Real `set_currentValue` -> SetCurrentValue (IL, 2026-11-12) stores ANY string and fires
    // onValueChangeHandlers with it -- it never checks the value against popupValues (it only looks
    // the value up afterwards to move the highlight). Modelled exactly, because that acceptance is
    // the hazard `ui set` has to guard against; a stub that refused unknown values would hide it.
    string _currentValue;
    public string currentValue
    {
        get { return _currentValue; }
        set
        {
            if (_currentValue == value) return;
            _currentValue = value;
            if (onValueChangeHandlers != null) onValueChangeHandlers(value);
        }
    }
}

/// <summary>
/// VaM's own colour-picker control (real type, verified: probe_api.ps1 -Type HSVColorPicker).
/// Declared minimally -- `SetHSV`, the real setter `ui set`'s widget-fallback route calls,
/// `currentHSVColor`, the real field it reads back afterwards rather than echoing the request
/// unchecked, plus `hueSlider`/`redSlider`/`greenSlider`/`blueSlider` (P4-27 item 4: the real four
/// `F Slider ...Slider` fields, same purpose as UIPopup.topButton above).
/// </summary>
public class HSVColorPicker
{
    public HSVColor currentHSVColor;
    public UnityEngine.UI.Slider hueSlider;
    public UnityEngine.UI.Slider redSlider;
    public UnityEngine.UI.Slider greenSlider;
    public UnityEngine.UI.Slider blueSlider;

    public void SetHSV(HSVColor hsv, bool callback) { currentHSVColor = hsv; }
}

// Verified real (probe_api.ps1 -Type UITabSelector): M SetActiveTab(String), P String activeTabName.
// VaM's main menu runs its own default-tab (File) init some frames after a fresh open, which can
// switch the tab back after `ui activate` set it (seen live 2026-11-12, past the old 0.5 s window).
// `Stub_OnSetActiveTab` lets a test model that clobber or a selector that refuses.
public class UITabSelector : UnityEngine.MonoBehaviour
{
    public string activeTabName { get; set; }
    public int Stub_SetActiveTabCalls;
    public System.Func<string, string> Stub_OnSetActiveTab;   // (requested) -> what actually becomes active

    // P1-6 (b). Real: `M Boolean HasTab(String)`. The five names below are the ones seen in VaM's
    // own code (IL/UiOps); a test can add or clear them.
    public readonly System.Collections.Generic.HashSet<string> Stub_Tabs =
        new System.Collections.Generic.HashSet<string>
        { "TabSessionPlugins", "TabScenePlugins", "TabAddAtom", "TabUserPrefs", "TabSecurity" };
    public bool HasTab(string name) { return name != null && Stub_Tabs.Contains(name); }

    public void SetActiveTab(string tab)
    {
        Stub_SetActiveTabCalls++;
        activeTabName = Stub_OnSetActiveTab == null ? tab : Stub_OnSetActiveTab(tab);
    }

    /// <summary>P1-6 (d): a tab the way VaM builds one -- a CHILD of the selector carrying a UITab,
    /// named by its GameObject (IL: HasTab/SetActiveTab walk the selector's own children,
    /// GetComponent&lt;UITab&gt;, compare get_name). Also registered for HasTab.</summary>
    public UITab Stub_AddTabChild(string name)
    {
        var go = new UnityEngine.GameObject();
        go.name = name;
        var tab = new UITab();
        go.Stub_AddComponent(tab);
        tab.Stub_BindGameObject(go);
        transform.Stub_AddChild(go.transform);
        Stub_Tabs.Add(name);
        return tab;
    }
}

/// <summary>P1-6 (d). Real (IL: `GetComponent&lt;UITab&gt;` in UITabSelector.HasTab): the marker on
/// each tab child.</summary>
public class UITab : UnityEngine.MonoBehaviour { }

// G-015 context. Verified real (probe_api.ps1): UIProvider : MonoBehaviour;
// MVRScriptControllerUI : UIProvider { F Text label; F Button openUIButton; ... };
// MVRPluginUI : UIProvider { F Text uidText; F Button reloadButton, removeButton, ... }.
// In VaM's plugin list every row's "Open Custom UI..." / Reload / Remove looks identical; the row
// object holding the button is what says WHICH plugin it acts on.
public class UIProvider : UnityEngine.MonoBehaviour { }

public class MVRScriptControllerUI : UIProvider
{
    public UnityEngine.UI.Text label;
    public UnityEngine.UI.Button openUIButton;
}

public class MVRPluginUI : UIProvider
{
    public UnityEngine.UI.Text uidText;
}

// P1-13 (c): VaM's preset-manager storable (real: MeshVR.PresetManagerControl : JSONStorable). The
// session one registers the same LoadPresetWithPath / StorePresetWithName surface a Person's
// AppearancePresets does, because it is the same class.
namespace MeshVR
{
    public class PresetManagerControl : JSONStorable { }

    /// <summary>Spec 2026-11-20 frame-stats: real `MeshVR.PerfMon` (Cecil, Assembly-CSharp): static
    /// Single fields PerfMon updates every frame whether or not its overlay is on.</summary>
    public class PerfMon : UnityEngine.MonoBehaviour
    {
        public static float totalTime;
        public static float physicsTime;
        public static float scriptsTime;
        public static float preRenderTime;
        public static float renderTime;
        public static float waitTime;
    }
}
