// P7-05: the bridge's heartbeat carries HOW FAST VaM IS RUNNING, so vam_health can say it.
//
// Live 2026-10-09: VaM rendered ~10-15 fps unfocused and the simulation ran at ~40% of real time
// (2 physics steps max per rendered frame), so every wall-clock wait an agent chose was ~2.4x too
// short -- and nothing on the surface said so. The measurement is taken on the MAIN thread (only it
// may read Unity's clocks) over a rolling window, and copied into the heartbeat the connection thread
// sends.
using SimpleJSON;
using UnityEngine;
using Xunit;

namespace VamMcp.Tests
{
    public class RuntimeClockTests
    {
        static float F(JSONNode n)
        {
            return float.Parse(n.Value, System.Globalization.CultureInfo.InvariantCulture);
        }

        [Fact]
        public void THE_HEARTBEAT_REPORTS_FPS_PHYSICS_SPEED_AND_FOCUS()
        {
            using (var w = new VamWorld())
            {
                Time.Stub_SimRate = 0.4f;
                Application.isFocused = false;
                for (int i = 0; i < 180; i++)          // 3 s at the stub's 60 fps
                {
                    Time.frameCount++;
                    w.Bridge.T_TickRuntimeClock();
                }

                JSONNode hb = w.Bridge.T_HeartbeatPayload();

                Assert.InRange(F(hb["fps"]), 55f, 65f);
                Assert.InRange(F(hb["physicsSpeed"]), 0.38f, 0.42f);
                Assert.Equal("false", hb["focused"].Value);
            }
        }

        [Fact]
        public void THE_HEARTBEAT_CARRIES_UNITYS_HEAP_FIGURES()
        {
            // Spec 2026-11-20 (perf request 1, bonus): Mono used/heap and Unity allocated/reserved,
            // sampled on the MAIN thread with the frame rate, sent with the heartbeat (no call).
            using (var w = new VamWorld())
            {
                UnityEngine.Profiling.Profiler.Stub_MonoUsed = 111L;
                UnityEngine.Profiling.Profiler.Stub_MonoHeap = 222L;
                UnityEngine.Profiling.Profiler.Stub_Allocated = 333L;
                UnityEngine.Profiling.Profiler.Stub_Reserved = 4444444444L;   // past int range
                for (int i = 0; i < 180; i++)
                {
                    Time.frameCount++;
                    w.Bridge.T_TickRuntimeClock();
                }

                JSONNode hb = w.Bridge.T_HeartbeatPayload();

                Assert.Equal("111", hb["monoUsedBytes"].Value);
                Assert.Equal("222", hb["monoHeapBytes"].Value);
                Assert.Equal("333", hb["allocatedBytes"].Value);
                Assert.Equal("4444444444", hb["reservedBytes"].Value);
            }
        }

        static void TickThreeSeconds(VamWorld w)
        {
            for (int i = 0; i < 180; i++)
            {
                Time.frameCount++;
                w.Bridge.T_TickRuntimeClock();
            }
        }

        [Fact]
        public void THE_HEARTBEAT_CARRIES_UNITYS_OWN_XR_STATE()
        {
            // Perf request G, perf-review ruling 1: SteamVR seeing a headset does not mean VaM came
            // up in VR, so ask Unity itself, on the main thread, with the frame rate.
            using (var w = new VamWorld())
            {
                UnityEngine.XR.XRSettings.Stub_Enabled = true;
                UnityEngine.XR.XRSettings.Stub_LoadedDeviceName = "OpenVR";
                UnityEngine.XR.XRSettings.Stub_IsDeviceActive = true;
                UnityEngine.XR.XRSettings.Stub_EyeTextureWidth = 2016;
                UnityEngine.XR.XRSettings.Stub_EyeTextureHeight = 2240;
                UnityEngine.XR.XRSettings.Stub_EyeTextureResolutionScale = 1.25f;
                UnityEngine.XR.XRDevice.Stub_IsPresent = true;
                UnityEngine.XR.XRDevice.Stub_Model = "Oculus Quest3";
                UnityEngine.XR.XRDevice.Stub_RefreshRate = 90f;
                UnityEngine.XR.XRDevice.Stub_UserPresence = UnityEngine.XR.UserPresenceState.Present;
                TickThreeSeconds(w);

                JSONNode xr = w.Bridge.T_HeartbeatPayload()["xr"];

                Assert.Equal("true", xr["enabled"].Value);
                Assert.Equal("OpenVR", xr["loadedDeviceName"].Value);
                Assert.Equal("true", xr["isDeviceActive"].Value);
                Assert.Equal("true", xr["isPresent"].Value);
                Assert.Equal("Oculus Quest3", xr["model"].Value);
                Assert.Equal(90f, F(xr["refreshRate"]));
                Assert.Equal("Present", xr["userPresence"].Value);
                Assert.Equal("2016", xr["eyeTextureWidth"].Value);
                Assert.Equal("2240", xr["eyeTextureHeight"].Value);
                Assert.Equal(1.25f, F(xr["eyeTextureResolutionScale"]));
            }
        }

        [Fact]
        public void DESKTOP_MODE_SAYS_XR_IS_OFF_RATHER_THAN_SAYING_NOTHING()
        {
            using (var w = new VamWorld())
            {
                TickThreeSeconds(w);
                JSONNode xr = w.Bridge.T_HeartbeatPayload()["xr"];
                Assert.Equal("false", xr["enabled"].Value);
                Assert.Equal("false", xr["isPresent"].Value);
                Assert.Equal("Unsupported", xr["userPresence"].Value);
            }
        }

        [Fact]
        public void AN_XR_READ_THAT_THROWS_LEAVES_ONLY_THAT_FIELD_OUT()
        {
            using (var w = new VamWorld())
            {
                UnityEngine.XR.XRDevice.Stub_Model = "Index";
                UnityEngine.XR.XRSettings.Stub_ThrowOn = "refreshRate";
                TickThreeSeconds(w);
                JSONNode xr = w.Bridge.T_HeartbeatPayload()["xr"];
                Assert.DoesNotContain("refreshRate", xr.ToString());
                Assert.Equal("Index", xr["model"].Value);
                Assert.Equal("false", xr["enabled"].Value);
            }
        }

        [Fact]
        public void A_STALE_MEASUREMENT_CARRIES_NO_XR_STATE()
        {
            using (var w = new VamWorld())
            {
                double now = 100.0;
                w.Bridge.T_SetRuntimeClockNow(() => now);
                UnityEngine.XR.XRSettings.Stub_Enabled = true;
                for (int i = 0; i < 70; i++) { Time.frameCount++; w.Bridge.T_TickRuntimeClock(); }
                Assert.Equal("true", w.Bridge.T_HeartbeatPayload()["xr"]["enabled"].Value);
                now += 5.0;
                Assert.DoesNotContain("xr", w.Bridge.T_HeartbeatPayload().ToString());
            }
        }

        [Fact]
        public void A_ZERO_HEAP_FIGURE_IS_LEFT_OUT_NOT_SENT_AS_ZERO()
        {
            // Unity reports 0 where it cannot measure (a non-development build may): absent, never 0.
            using (var w = new VamWorld())
            {
                UnityEngine.Profiling.Profiler.Stub_MonoUsed = 0L;
                UnityEngine.Profiling.Profiler.Stub_MonoHeap = 5L;
                for (int i = 0; i < 180; i++)
                {
                    Time.frameCount++;
                    w.Bridge.T_TickRuntimeClock();
                }

                JSONNode hb = w.Bridge.T_HeartbeatPayload();

                Assert.DoesNotContain("monoUsedBytes", hb.ToString());
                Assert.Equal("5", hb["monoHeapBytes"].Value);
            }
        }

        [Fact]
        public void THE_REAL_UPDATE_LOOP_FEEDS_THE_REAL_HEARTBEAT_FRAME()
        {
            // End to end inside the plugin: VaM's Update() measures, and the frame the connection
            // thread sends carries it. Either wire left out and agents are blind again.
            using (var w = new VamWorld())
            {
                Time.Stub_SimRate = 0.5f;
                for (int i = 0; i < 180; i++)
                {
                    Time.frameCount++;
                    w.Bridge.T_UpdateForReal();
                }

                Frame hb = w.Bridge.T_HeartbeatFrame();

                Assert.Equal(FrameType.Heartbeat, hb.Type);
                Assert.InRange(F(hb.Payload["physicsSpeed"]), 0.48f, 0.52f);
            }
        }

        [Fact]
        public void A_MEASUREMENT_FROM_A_STALLED_MAIN_THREAD_IS_WITHHELD_NOT_REPEATED()
        {
            // Review of P7-05: the CONNECTION thread keeps sending heartbeats while VaM's main thread
            // is stuck (a scene-load freeze), and it re-sent the last completed window -- "60 fps"
            // about a game doing 0. The payload states how old the measurement is and drops the
            // numbers once it is older than a few windows.
            using (var w = new VamWorld())
            {
                double now = 100.0;
                w.Bridge.T_SetRuntimeClockNow(() => now);
                for (int i = 0; i < 70; i++) { Time.frameCount++; w.Bridge.T_TickRuntimeClock(); }

                JSONNode fresh = w.Bridge.T_HeartbeatPayload();
                Assert.NotEqual("", fresh["fps"].Value);
                Assert.InRange(F(fresh["measuredAgoSec"]), 0f, 0.01f);

                now += 5.0;   // the main thread stopped ticking for 5 s
                JSONNode stale = w.Bridge.T_HeartbeatPayload();
                Assert.Equal("", stale["fps"].Value);
                Assert.Equal("", stale["physicsSpeed"].Value);
                Assert.InRange(F(stale["measuredAgoSec"]), 4.9f, 5.1f);
            }
        }

        [Fact]
        public void BEFORE_A_FULL_WINDOW_THE_HEARTBEAT_CLAIMS_NO_NUMBERS()
        {
            // A rate from two frames is noise presented as a measurement.
            using (var w = new VamWorld())
            {
                Time.frameCount++;
                w.Bridge.T_TickRuntimeClock();
                JSONNode hb = w.Bridge.T_HeartbeatPayload();
                Assert.Equal("", hb["fps"].Value);
                Assert.Equal("", hb["physicsSpeed"].Value);
                // Nor an AGE: nothing has been measured, so "measured N s ago" would be invented.
                Assert.Equal("", hb["measuredAgoSec"].Value);
            }
        }
    }
}
