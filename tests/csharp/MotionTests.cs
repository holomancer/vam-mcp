// SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
// The motion DRIVER -- start / tick / stop over a controller or a float param. The tick is what
// FixedUpdate runs; the tests step it by hand on the stub clock (frameCount/60).
using SimpleJSON;
using UnityEngine;
using Xunit;

namespace VamMcp.Tests
{
    public class MotionTests
    {
        const string Sine = "{\"kind\":\"sine\",\"amplitude\":0.02,\"hz\":1}";

        static FreeControllerV3 StageHip(VamWorld w, string uid = "Person")
        {
            var atom = new Atom { uid = uid, type = "Person" };
            var root = new FreeControllerV3 { name = "control" };
            var hip = new FreeControllerV3 { name = "hipControl" };
            hip.transform.position = new Vector3(0f, 1f, 0f);
            atom.mainController = root;
            atom.freeControllers = new[] { root, hip };
            w.Controller.Stub_Atoms[uid] = atom;
            return hip;
        }

        internal static JSONNode Call(VamWorld w, JSONClass a)
        {
            var p = new JSONClass();
            p["tool"] = "motion";
            p["arguments"] = a;
            return w.Bridge.T_Dispatch(p, "m-" + w.Bridge.Replies.Count);
        }

        static JSONClass Start(string profile, float seconds, params string[] extra)
        {
            JSONClass a = Args.Of("mode", "start", "atom", "Person", "controller", "hipControl");
            a["axis"] = JSON.Parse("{\"x\":0,\"y\":0,\"z\":1}");
            a["profile"] = JSON.Parse(profile);
            if (seconds > 0f) a["seconds"] = seconds.ToString(System.Globalization.CultureInfo.InvariantCulture);
            for (int i = 0; i + 1 < extra.Length; i += 2) a[extra[i]] = extra[i + 1];
            return a;
        }

        internal static void Tick(VamWorld w, int n)
        {
            for (int i = 0; i < n; i++) { Time.frameCount += 1; w.Bridge.T_MotionTick(); }
        }

        static JSONNode Status(VamWorld w) { return Call(w, Args.Of("mode", "status"))["content"]; }

        [Fact]
        public void ANonFiniteOverrideIsOmittedSoAWorkingStatusIsNotAnError()
        {
            // Physics blowing a position up makes maxOverride Infinity; sent as it is, the hub would
            // refuse the whole status -- or a STOP that had worked.
            using (var w = new VamWorld())
            {
                FreeControllerV3 hip = StageHip(w);
                Assert.True(Call(w, Start(Sine, 2f))["ok"].AsBool);
                Tick(w, 2);
                hip.transform.position = new Vector3(0f, 1f, float.PositiveInfinity);
                Tick(w, 1);
                JSONNode s = Status(w);
                Assert.Null(s["maxOverride"] as JSONData);
                Assert.True(s["ticks"].AsInt >= 2);
            }
        }

        [Fact]
        public void StartDrivesTheControllerAlongTheAxisByTheProfileValue()
        {
            using (var w = new VamWorld())
            {
                FreeControllerV3 hip = StageHip(w);
                float t0 = Time.fixedTime;
                Assert.True(Call(w, Start(Sine, 2f))["ok"].AsBool);
                Tick(w, 15);   // 0.25 s at 1/60
                float t = Time.fixedTime - t0;
                float want = 0.02f * (float)System.Math.Sin(2.0 * System.Math.PI * t);
                Assert.Equal(want, hip.transform.position.z, 4);
                Assert.Equal(1f, hip.transform.position.y, 5);
                JSONNode s = Status(w);
                Assert.True(s["running"].AsBool);
                Assert.Equal(15, s["ticks"].AsInt);
            }
        }

        [Fact]
        public void ItCompletesAtSecondsAndRestoresTheStartPosition()
        {
            using (var w = new VamWorld())
            {
                FreeControllerV3 hip = StageHip(w);
                Call(w, Start(Sine, 0.5f));
                Tick(w, 60);   // 0.5 s run + the 0.3 s eased restore
                JSONNode s = Status(w);
                Assert.False(s["running"].AsBool);
                Assert.Equal("completed", s["stopReason"].Value);
                Assert.True(s["restored"].AsBool);
                Assert.Equal(0f, (hip.transform.position - new Vector3(0f, 1f, 0f)).magnitude, 5);
            }
        }

        [Fact]
        public void WithoutRestoreItStaysWhereTheLastTickPutIt()
        {
            using (var w = new VamWorld())
            {
                FreeControllerV3 hip = StageHip(w);
                Call(w, Start("{\"kind\":\"keyframes\",\"points\":[{\"t\":0,\"v\":0},{\"t\":0.5,\"v\":0.04}]}", 0f,
                              "restore", "false"));
                Tick(w, 45);
                Assert.Equal("completed", Status(w)["stopReason"].Value);
                // Completion writes value(seconds) itself, so the ramp does not end one tick short
                // (~1.3 mm here).
                Assert.Equal(0.04f, hip.transform.position.z, 5);
            }
        }

        [Fact]
        public void StopEndsItAndRestores()
        {
            using (var w = new VamWorld())
            {
                FreeControllerV3 hip = StageHip(w);
                Call(w, Start(Sine, 5f));
                Tick(w, 15);   // ~0.25 s: displaced ~20 mm
                float held = hip.transform.position.z;
                JSONNode r = Call(w, Args.Of("mode", "stop"))["content"];
                Assert.Equal("stopped", r["stopReason"].Value);
                // No snap back -- the stop itself writes nothing ...
                Assert.Equal(held, hip.transform.position.z, 6);
                Tick(w, 9);    // ... the restore is EASED: about half-way after half its 0.3 s
                Assert.InRange(hip.transform.position.z, held * 0.3f, held * 0.7f);
                Tick(w, 12);
                Assert.Equal(0f, hip.transform.position.z, 5);
                Assert.True(Status(w)["restored"].AsBool);
                Tick(w, 10);   // and then nothing moves it
                Assert.Equal(0f, hip.transform.position.z, 5);
            }
        }

        [Theory]
        [InlineData("grabbed")]
        [InlineData("possessed")]
        [InlineData("target-gone")]
        [InlineData("scene-load")]
        [InlineData("link-lost")]
        public void ItYieldsAndSaysWhy(string cause)
        {
            using (var w = new VamWorld())
            {
                FreeControllerV3 hip = StageHip(w);
                Call(w, Start(Sine, 5f));
                Tick(w, 5);
                switch (cause)
                {
                    case "grabbed": hip.isGrabbing = true; break;
                    case "possessed": hip.possessed = true; break;
                    case "target-gone": w.Controller.Stub_Atoms["Person"].SetOn(false); break;
                    case "scene-load": w.Controller.isLoading = true; break;
                    case "link-lost": w.Bridge.Stub_HubConnected = false; break;
                }
                Tick(w, 1);
                float at = hip.transform.position.z;
                Tick(w, 30);
                JSONNode s = Status(w);
                Assert.False(s["running"].AsBool);
                Assert.Equal(cause, s["stopReason"].Value);
                // A yield never restores -- not out of the user's hand, not into a loading scene, not
                // with no one in control. The start pose is reported instead.
                Assert.False(s["restored"].AsBool);
                Assert.Equal(at, hip.transform.position.z, 6);
                Assert.Equal(1f, s["startPosition"]["y"].AsFloat, 5);
                w.Controller.isLoading = false;
            }
        }

        [Fact]
        public void AParamIsRestoredToItsStartValueOnStop()
        {
            using (var w = new VamWorld())
            {
                var atom = new Atom { uid = "Person", type = "Person" };
                var st = new JSONStorable();
                var f = new JSONStorableFloat { val = 0.3f };
                st.Stub_FloatParams["scrub"] = f;
                atom.Stub_Storables["Timeline"] = st;
                w.Controller.Stub_Atoms["Person"] = atom;
                JSONClass a = Args.Of("mode", "start", "atom", "Person", "storable", "Timeline", "param", "scrub",
                                      "seconds", "5");
                a["profile"] = JSON.Parse(Sine);
                Call(w, a);
                Tick(w, 10);
                Assert.NotEqual(0.3f, f.val);
                Call(w, Args.Of("mode", "stop"));
                Tick(w, 20);
                Assert.Equal(0.3f, f.val, 5);
            }
        }

        [Theory]
        [InlineData(true)]
        [InlineData(false)]
        public void AControllerTheUserIsHoldingIsRefusedAtStart(bool grabbed)
        {
            using (var w = new VamWorld())
            {
                FreeControllerV3 hip = StageHip(w);
                if (grabbed) hip.isGrabbing = true; else hip.possessed = true;
                JSONNode r = Call(w, Start(Sine, 5f));
                Assert.Equal("precondition_failed", r["category"].Value);
                Assert.True(Status(w)["noDriver"].AsBool);
            }
        }

        [Theory]
        [InlineData("{\"kind\":\"keyframes\",\"points\":[{\"t\":0,\"v\":0.03},{\"t\":1,\"v\":0}]}")]
        [InlineData("{\"kind\":\"sine\",\"amplitude\":0.02,\"hz\":1,\"center\":0.05}")]
        [InlineData("{\"kind\":\"sine\",\"amplitude\":0.02,\"hz\":1,\"phase\":1.5707963}")]
        [InlineData("{\"kind\":\"riding\",\"seed\":1,\"minStroke\":0.01,\"maxStroke\":0.02,\"minSpeed\":0.1,\"maxSpeed\":0.2,\"center\":0.02}")]
        public void AProfileThatDoesNotStartAtZeroIsRefusedItWouldJump(string profile)
        {
            // value(0) != 0 teleports the target on the first tick -- the stepped motion this driver
            // exists to prevent.
            using (var w = new VamWorld())
            {
                StageHip(w);
                JSONNode r = Call(w, Start(profile, 2f));
                Assert.Equal("bad_request", r["category"].Value);
                Assert.Contains("jump", r["error"].Value);
            }
        }

        [Fact]
        public void AGrabDuringTheEasedRestoreAbandonsIt()
        {
            using (var w = new VamWorld())
            {
                FreeControllerV3 hip = StageHip(w);
                Call(w, Start(Sine, 5f));
                Tick(w, 15);
                Call(w, Args.Of("mode", "stop"));
                Tick(w, 5);
                hip.isGrabbing = true;
                Tick(w, 1);
                float at = hip.transform.position.z;
                Tick(w, 30);
                Assert.Equal(at, hip.transform.position.z, 6);
                Assert.False(Status(w)["restored"].AsBool);
            }
        }

        [Fact]
        public void ALeaseReleaseStopsWithoutRestoring()
        {
            // The hub stops the driver when its session's lease goes. Another session may already own
            // the body, so nothing may be written back.
            using (var w = new VamWorld())
            {
                FreeControllerV3 hip = StageHip(w);
                Call(w, Start(Sine, 5f));
                Tick(w, 15);
                float at = hip.transform.position.z;
                JSONNode r = Call(w, Args.Of("mode", "stop", "reason", "lease-released"))["content"];
                Assert.Equal("lease-released", r["stopReason"].Value);
                Tick(w, 30);
                Assert.Equal(at, hip.transform.position.z, 6);
                Assert.False(Status(w)["restored"].AsBool);
            }
        }

        [Fact]
        public void AnUnknownStopReasonIsAPlainStop()
        {
            using (var w = new VamWorld())
            {
                StageHip(w);
                Call(w, Start(Sine, 5f));
                Tick(w, 3);
                Assert.Equal("stopped",
                    Call(w, Args.Of("mode", "stop", "reason", "whatever"))["content"]["stopReason"].Value);
            }
        }

        [Fact]
        public void AGrabThatEndsAtOnceStillDoesNotStartARestore()
        {
            // The user grabs to stop it and lets go within a tick: the yield must not have queued a
            // restore that then moves the controller on its own after the hand is gone.
            using (var w = new VamWorld())
            {
                FreeControllerV3 hip = StageHip(w);
                Call(w, Start(Sine, 5f));
                Tick(w, 15);
                hip.isGrabbing = true;
                Tick(w, 1);
                hip.isGrabbing = false;
                float at = hip.transform.position.z;
                Tick(w, 30);
                Assert.Equal("grabbed", Status(w)["stopReason"].Value);
                Assert.Equal(at, hip.transform.position.z, 6);
            }
        }

        [Fact]
        public void AParamReplacedUnderTheDriverIsTargetGone()
        {
            // Timeline reloaded: the atom is on, but VaM serves a new param object, not the one the
            // driver holds. Writing the held one is writing nothing.
            using (var w = new VamWorld())
            {
                var atom = new Atom { uid = "Person", type = "Person" };
                var st = new JSONStorable();
                st.Stub_FloatParams["scrub"] = new JSONStorableFloat { val = 0.3f };
                atom.Stub_Storables["Timeline"] = st;
                w.Controller.Stub_Atoms["Person"] = atom;
                JSONClass a = Args.Of("mode", "start", "atom", "Person", "storable", "Timeline", "param", "scrub",
                                      "seconds", "5");
                a["profile"] = JSON.Parse(Sine);
                Call(w, a);
                Tick(w, 5);
                st.Stub_FloatParams["scrub"] = new JSONStorableFloat { val = 0.9f };
                Tick(w, 1);
                Assert.Equal("target-gone", Status(w)["stopReason"].Value);
            }
        }

        [Fact]
        public void AnExceptionInATickStopsTheDriverOnceAndSaysSo()
        {
            // An exception every FixedUpdate would flood VaM's log at 72/s.
            using (var w = new VamWorld())
            {
                var atom = new Atom { uid = "Person", type = "Person" };
                var st = new JSONStorable();
                var f = new JSONStorableFloat { val = 0.3f };
                st.Stub_FloatParams["scrub"] = f;
                atom.Stub_Storables["Timeline"] = st;
                w.Controller.Stub_Atoms["Person"] = atom;
                JSONClass a = Args.Of("mode", "start", "atom", "Person", "storable", "Timeline", "param", "scrub",
                                      "seconds", "5");
                a["profile"] = JSON.Parse(Sine);
                Call(w, a);
                Tick(w, 3);
                f.Stub_Transform = (incoming, current) => { throw new System.InvalidOperationException("boom"); };
                Tick(w, 5);
                JSONNode s = Status(w);
                Assert.False(s["running"].AsBool);
                Assert.StartsWith("error", s["stopReason"].Value);
                Assert.Contains("boom", s["stopReason"].Value);
                Assert.False(s["restored"].AsBool);
            }
        }

        [Fact]
        public void TheProfileClockStaysEvenAfterHoursOfUptime()
        {
            // `fixedTime - start` in float is quantised to ~2 ms after ~4.5 h of uptime, so a linear
            // ramp's per-tick steps would jitter. The driver's clock accumulates per tick instead.
            using (var w = new VamWorld())
            {
                Time.frameCount = 60 * 60 * 60 * 6;   // ~6 h of frames at 60/s
                FreeControllerV3 hip = StageHip(w);
                Call(w, Start("{\"kind\":\"keyframes\",\"points\":[{\"t\":0,\"v\":0},{\"t\":2,\"v\":0.2}]}", 0f,
                              "restore", "false"));
                float prev = hip.transform.position.z;
                float minStep = float.MaxValue, maxStep = 0f;
                for (int i = 0; i < 60; i++)
                {
                    Tick(w, 1);
                    float z = hip.transform.position.z, step = z - prev;
                    prev = z;
                    if (i == 0) continue;   // the first tick writes t = 0
                    if (step < minStep) minStep = step;
                    if (step > maxStep) maxStep = step;
                }
                Assert.True(maxStep - minStep < 1e-5f, "steps jitter: " + minStep + " .. " + maxStep);
            }
        }

        [Fact]
        public void ASecondStartWhileOneRunsIsRefused()
        {
            using (var w = new VamWorld())
            {
                StageHip(w);
                Call(w, Start(Sine, 5f));
                JSONNode r = Call(w, Start(Sine, 5f));
                Assert.Equal("precondition_failed", r["category"].Value);
            }
        }

        [Fact]
        public void AControllerWhoseWritesAreIgnoredIsRefused()
        {
            // positionState Off (an IK hint) ignores writes; a link state follows its link. Only On.
            using (var w = new VamWorld())
            {
                FreeControllerV3 hip = StageHip(w);
                hip.currentPositionState = "Off";
                JSONNode r = Call(w, Start(Sine, 5f));
                Assert.Equal("precondition_failed", r["category"].Value);
                Assert.Contains("Off", r["error"].Value);
            }
        }

        [Fact]
        public void SomethingElseMovingTheTargetShowsAsAnOverride()
        {
            using (var w = new VamWorld())
            {
                FreeControllerV3 hip = StageHip(w);
                Call(w, Start(Sine, 5f));
                Tick(w, 3);
                Assert.Equal(0f, Status(w)["maxOverride"].AsFloat, 5);
                hip.transform.position += new Vector3(0.05f, 0f, 0f);
                Tick(w, 1);
                Assert.Equal(0.05f, Status(w)["maxOverride"].AsFloat, 4);
            }
        }

        [Fact]
        public void ALocalAxisIsTheControllersFrameAtStart()
        {
            using (var w = new VamWorld())
            {
                FreeControllerV3 hip = StageHip(w);
                hip.transform.right = new Vector3(0f, 0f, -1f);
                hip.transform.forward = new Vector3(1f, 0f, 0f);   // local +z points along world +x
                Call(w, Start("{\"kind\":\"keyframes\",\"points\":[{\"t\":0,\"v\":0},{\"t\":0.1,\"v\":0.03},{\"t\":1,\"v\":0.03}]}", 0f,
                              "space", "local"));
                Tick(w, 12);
                Assert.Equal(0.03f, hip.transform.position.x, 4);
                Assert.Equal(0f, hip.transform.position.z, 4);
            }
        }

        [Fact]
        public void AFloatParamIsDrivenAsAnOffsetFromItsStartAndClampedToItsRange()
        {
            using (var w = new VamWorld())
            {
                var atom = new Atom { uid = "Person", type = "Person" };
                var st = new JSONStorable();
                var f = new JSONStorableFloat { val = 0.3f, min = 0f, max = 0.5f, constrained = true };
                st.Stub_FloatParams["scrub"] = f;
                atom.Stub_Storables["Timeline"] = st;
                w.Controller.Stub_Atoms["Person"] = atom;
                JSONClass a = Args.Of("mode", "start", "atom", "Person", "storable", "Timeline", "param", "scrub");
                a["profile"] = JSON.Parse("{\"kind\":\"keyframes\",\"points\":[{\"t\":0,\"v\":0},{\"t\":1,\"v\":0.4}]}");
                a["restore"] = "false";
                Assert.True(Call(w, a)["ok"].AsBool, w.Bridge.LastReply == null ? "" : "");
                Tick(w, 15);   // 0.25 s: 0.3 + 0.1
                Assert.Equal(0.4f, f.val, 2);
                Tick(w, 60);   // past 1 s: 0.3 + 0.4 = 0.7, clamped to 0.5
                Assert.Equal(0.5f, f.val, 4);
                Assert.True(Status(w)["clamped"].AsInt > 0);
            }
        }

        [Theory]
        [InlineData("seconds", "121")]
        [InlineData("seconds", "NaN")]
        public void ABadRunLengthIsRefused(string key, string value)
        {
            using (var w = new VamWorld())
            {
                StageHip(w);
                JSONNode r = Call(w, Start(Sine, 0f, key, value));
                Assert.Equal("bad_request", r["category"].Value);
                Assert.Contains("seconds", r["error"].Value);
            }
        }

        [Fact]
        public void ASineWithoutSecondsIsRefusedItHasNoNaturalEnd()
        {
            using (var w = new VamWorld())
            {
                StageHip(w);
                Assert.Equal("bad_request", Call(w, Start(Sine, 0f))["category"].Value);
            }
        }

        [Fact]
        public void BothAControllerAndAParamIsRefused()
        {
            using (var w = new VamWorld())
            {
                StageHip(w);
                Assert.Equal("bad_request", Call(w, Start(Sine, 2f, "storable", "x", "param", "y"))["category"].Value);
            }
        }

        [Fact]
        public void AZeroAxisIsRefused()
        {
            using (var w = new VamWorld())
            {
                StageHip(w);
                JSONClass a = Start(Sine, 2f);
                a["axis"] = JSON.Parse("{\"x\":0,\"y\":0,\"z\":0}");
                Assert.Equal("bad_request", Call(w, a)["category"].Value);
            }
        }

        [Fact]
        public void StatusWithNoDriverSaysSoAndIsNotAnError()
        {
            using (var w = new VamWorld())
            {
                JSONNode r = Call(w, Args.Of("mode", "status"));
                Assert.True(r["ok"].AsBool);
                Assert.False(r["content"]["running"].AsBool);
                Assert.True(r["content"]["noDriver"].AsBool);
            }
        }

        [Fact]
        public void EngagementIsSampledOnEveryTick()
        {
            using (var w = new VamWorld())
            {
                StageHip(w);
                // A male with a straight +y shaft and a receiver with the opening on it (EngagementTests'
                // geometry): engaged on every tick.
                var man = new Atom { uid = "Man", type = "Person" };
                Cap(man, "AutoColliderGen1Hard", new Vector3(0, 0.03f, 0), 0.06f, 0.01f);
                Cap(man, "AutoColliderGen2Hard", new Vector3(0, 0.06f, 0), 0.04f, 0.012f);
                Cap(man, "AutoColliderGen3aHard", new Vector3(0, 0.10f, 0), 0.04f, 0.011f);
                Cap(man, "AutoColliderGen3bHard", new Vector3(0, 0.13f, 0), 0.02f, 0.01f);
                w.Controller.Stub_Atoms["Man"] = man;
                var woman = new Atom { uid = "Woman", type = "Person" };
                woman.rigidbodies = new[]
                {
                    new Rigidbody { name = "LabiaTrigger", position = new Vector3(0, 0.05f, 0) },
                    new Rigidbody { name = "VaginaTrigger", position = new Vector3(0, 0.02f, 0) },
                };
                w.Controller.Stub_Atoms["Woman"] = woman;
                JSONClass a = Start(Sine, 1f);
                a["engagement"] = JSON.Parse("{\"male\":\"Man\",\"receiver\":\"Woman\"}");
                Assert.True(Call(w, a)["ok"].AsBool);
                Tick(w, 30);
                JSONNode eng = Status(w)["engagement"];
                Assert.Equal(1f, eng["engagedFraction"].AsFloat, 3);
                Assert.InRange(eng["readSeconds"].AsFloat, 0.45f, 0.52f);
            }
        }

        [Fact]
        public void EngagementLandmarksThatDoNotResolveRefuseTheStart()
        {
            using (var w = new VamWorld())
            {
                StageHip(w);
                JSONClass a = Start(Sine, 1f);
                a["engagement"] = JSON.Parse("{\"male\":\"Nobody\",\"receiver\":\"Woman\"}");
                Assert.Equal("not_found", Call(w, a)["category"].Value);
                Assert.True(Status(w)["noDriver"].AsBool);
            }
        }

        static void Cap(Atom atom, string name, Vector3 pos, float height, float radius)
        {
            var c = new CapsuleCollider { height = height, radius = radius };
            var go = new GameObject();
            go.name = name;
            go.Stub_AddComponent(c);
            c.Stub_BindGameObject(go);
            c.transform.position = pos;
            atom.Stub_Children.Add(c);
        }

        [Fact]
        public void AStartDuringTheEasedRestoreIsRefusedSoItCannotTakeAHalfRestoredStart()
        {
            using (var w = new VamWorld())
            {
                FreeControllerV3 hip = StageHip(w);
                float home = hip.transform.position.z;
                Call(w, Start(Sine, 5f));
                Tick(w, 15);
                Call(w, Args.Of("mode", "stop"));
                Tick(w, 5);
                JSONNode r = Call(w, Start(Sine, 5f));
                Assert.Equal("queue_full", r["category"].Value);   // retriable
                Tick(w, 30);
                Assert.Equal(home, hip.transform.position.z, 6);
                Assert.True(Call(w, Start(Sine, 5f))["ok"].AsBool);
            }
        }

        [Fact]
        public void ALeaseReleaseDuringTheEasedRestoreEndsTheRestore()
        {
            // Another session may own the body now, so not even the restore may write.
            using (var w = new VamWorld())
            {
                FreeControllerV3 hip = StageHip(w);
                Call(w, Start(Sine, 5f));
                Tick(w, 15);
                Call(w, Args.Of("mode", "stop"));
                Tick(w, 5);
                float at = hip.transform.position.z;
                JSONNode r = Call(w, Args.Of("mode", "stop", "reason", "lease-released"))["content"];
                Assert.Equal("lease-released", r["stopReason"].Value);
                Tick(w, 30);
                Assert.Equal(at, hip.transform.position.z, 6);
                Assert.False(Status(w)["restored"].AsBool);
            }
        }
    }
}
