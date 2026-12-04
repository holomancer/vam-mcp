// SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
// P1-14 (a), G-009: the engagement reading. Spec: docs/superpowers/specs/2026-11-12-engagement-reading-
// design.md -- ToySerialController's production formula, read from its installed source:
//   base = gen1.position - gen1.up * (gen1.height/2 - gen1.radius); up = gen1.up;
//   L = |base->gen2| + |gen2->gen3a| + |gen3a->gen3bTip|, gen3bTip = gen3b.position + gen3b.right*r;
//   opening = LabiaTrigger; canal = VaginaTrigger - LabiaTrigger;
//   t = clamp(dot(opening - base, up), 0, L); depth = L - t; lateral = |base + up*t - opening|.
// The geometry below is a STRAIGHT shaft along +y so every number is checkable by hand.
using SimpleJSON;
using UnityEngine;
using Xunit;

namespace VamMcp.Tests
{
    public class EngagementTests
    {
        // Gen1 centre y=0.03 (height 0.06, radius 0.01) -> base y = 0.03 - (0.03 - 0.01) = 0.01.
        // gen2 y=0.06, gen3a y=0.10, gen3b y=0.13 with right=+x, r=0.01 -> tip (0.01, 0.13, 0).
        // L = 0.05 + 0.04 + |(0,0.10)->(0.01,0.13)| = 0.09 + sqrt(0.0001+0.0009) = 0.09 + 0.0316228
        const float L = 0.1216228f;

        static void StageMale(VamWorld w, string uid = "Man")
        {
            var atom = new Atom { uid = uid, type = "Person" };
            Cap(atom, "AutoColliderGen1Hard", new Vector3(0, 0.03f, 0), 0.06f, 0.01f);
            Cap(atom, "AutoColliderGen2Hard", new Vector3(0, 0.06f, 0), 0.04f, 0.012f);
            Cap(atom, "AutoColliderGen3aHard", new Vector3(0, 0.10f, 0), 0.04f, 0.011f);
            Cap(atom, "AutoColliderGen3bHard", new Vector3(0, 0.13f, 0), 0.02f, 0.01f);
            w.Controller.Stub_Atoms[uid] = atom;
        }

        static void Cap(Atom atom, string name, Vector3 pos, float height, float radius)
        {
            var c = new CapsuleCollider { height = height, radius = radius };
            var go = new GameObject();
            go.name = name;
            go.Stub_AddComponent(c);
            c.Stub_BindGameObject(go);
            c.transform.position = pos;   // default basis: up=+y, right=+x
            atom.Stub_Children.Add(c);
        }

        static void StageFemale(VamWorld w, Vector3 labia, Vector3 vagina, string uid = "Her")
        {
            var atom = new Atom { uid = uid, type = "Person" };
            atom.rigidbodies = new[]
            {
                new Rigidbody { name = "LabiaTrigger", position = labia },
                new Rigidbody { name = "VaginaTrigger", position = vagina },
            };
            w.Controller.Stub_Atoms[uid] = atom;
        }

        static JSONNode Read(VamWorld w, params object[] extra)
        {
            JSONClass a = Args.Of("male", "Man", "receiver", "Her");
            for (int i = 0; i + 1 < extra.Length; i += 2) a[(string)extra[i]] = extra[i + 1].ToString();
            var p = new JSONClass();
            p["tool"] = "engagement";
            p["arguments"] = a;
            return w.Bridge.T_Dispatch(p, "e-1");
        }

        [Fact]
        public void AnOpeningOnTheShaftReadsDepthAlongItAndZeroLateral()
        {
            using (var w = new VamWorld())
            {
                StageMale(w);
                // Opening 0.04 above base on the axis: t = 0.04, depth = L - 0.04.
                StageFemale(w, new Vector3(0, 0.05f, 0), new Vector3(0, 0.02f, 0));
                JSONNode c = Read(w)["content"];
                Assert.Equal(0.04f, c["alongShaft"].AsFloat, 4);
                Assert.Equal(L - 0.04f, c["depth"].AsFloat, 4);
                Assert.Equal(0f, c["lateral"].AsFloat, 4);
                Assert.True(c["engaged"].AsBool);
                Assert.Equal(L, c["shaft"]["length"].AsFloat, 4);
                Assert.Equal("LabiaTrigger", c["opening"]["landmark"].Value);
            }
        }

        [Fact]
        public void A20mmMoveAlongTheAxisChangesDepthBy20mm()
        {
            // The T0 acceptance shape, offline: a commanded offset reads back as the same change.
            using (var w = new VamWorld())
            {
                StageMale(w);
                StageFemale(w, new Vector3(0, 0.05f, 0), new Vector3(0, 0.02f, 0));
                float d0 = Read(w)["content"]["depth"].AsFloat;
                StageFemale(w, new Vector3(0, 0.07f, 0), new Vector3(0, 0.04f, 0));
                float d1 = Read(w)["content"]["depth"].AsFloat;
                Assert.Equal(-0.02f, d1 - d0, 4);
            }
        }

        [Fact]
        public void AnOpeningBesideTheShaftIsLateralNotDepthAndNotEngaged()
        {
            using (var w = new VamWorld())
            {
                StageMale(w);
                StageFemale(w, new Vector3(0.03f, 0.05f, 0), new Vector3(0.03f, 0.02f, 0));
                JSONNode c = Read(w)["content"];
                Assert.Equal(0.03f, c["lateral"].AsFloat, 4);
                Assert.Equal(L - 0.04f, c["depth"].AsFloat, 4);
                Assert.False(c["engaged"].AsBool);   // default capture radius = gen2 radius 0.012
            }
        }

        [Fact]
        public void ACallerCaptureRadiusIsHonoured()
        {
            using (var w = new VamWorld())
            {
                StageMale(w);
                StageFemale(w, new Vector3(0.03f, 0.05f, 0), new Vector3(0.03f, 0.02f, 0));
                Assert.True(Read(w, "captureRadius", 0.05f)["content"]["engaged"].AsBool);
            }
        }

        [Fact]
        public void AnOpeningBeyondTheTipIsReportedClampedNotAsADepth()
        {
            using (var w = new VamWorld())
            {
                StageMale(w);
                StageFemale(w, new Vector3(0, 0.40f, 0), new Vector3(0, 0.37f, 0));
                JSONNode c = Read(w)["content"];
                Assert.Equal("past-tip", c["clamped"].Value);
                Assert.False(c["engaged"].AsBool);
                // Review finding 4: a clamped t is NOT a measured depth -- absent, never 0 or L.
                string wire = c.ToString();
                Assert.DoesNotContain("\"alongShaft\"", wire);
                Assert.DoesNotContain("\"depth\"", wire);
                Assert.DoesNotContain("\"depthNorm\"", wire);
            }
        }

        [Fact]
        public void AnOpeningBehindTheBaseIsClampedWithNoDepthNotFullyInserted()
        {
            // Before-base clamps t to 0, which would read depth = L, depthNorm = 1: "fully inserted".
            using (var w = new VamWorld())
            {
                StageMale(w);
                StageFemale(w, new Vector3(0, -0.05f, 0), new Vector3(0, -0.08f, 0));
                JSONNode c = Read(w)["content"];
                Assert.Equal("before-base", c["clamped"].Value);
                string wire = c.ToString();
                Assert.DoesNotContain("\"depth\"", wire);
                Assert.DoesNotContain("\"depthNorm\"", wire);
                Assert.True(c["lateral"].AsFloat > 0f);
            }
        }

        [Fact]
        public void AnAtomThatIsOffIsAnErrorNotAStaleReading()
        {
            // Review finding 5: an OFF atom's colliders and rigidbodies keep their last positions.
            using (var w = new VamWorld())
            {
                StageMale(w);
                StageFemale(w, new Vector3(0, 0.05f, 0), new Vector3(0, 0.02f, 0));
                w.Controller.Stub_Atoms["Man"].SetOn(false);
                JSONNode r = Read(w);
                Assert.Equal("precondition_failed", r["category"].Value);
                Assert.Contains("Man", r["error"].Value);
                Assert.Contains("off", r["error"].Value);
            }
            using (var w = new VamWorld())
            {
                StageMale(w);
                StageFemale(w, new Vector3(0, 0.05f, 0), new Vector3(0, 0.02f, 0));
                w.Controller.Stub_Atoms["Her"].SetOn(false);
                Assert.Equal("precondition_failed", Read(w)["category"].Value);
            }
        }

        [Fact]
        public void AReceiverTurnedOffMidWindowIsUnreadableTimeNotEngagedTime()
        {
            // Review finding 1, end to end: engaged for ~0.5 s, then the receiver goes off. The off
            // time is unreadable -- not charged as engaged -- and the fraction is of the time read.
            using (var w = new VamWorld())
            {
                StageMale(w);
                StageFemale(w, new Vector3(0, 0.05f, 0), new Vector3(0, 0.02f, 0));
                JSONClass a = Args.Of("male", "Man", "receiver", "Her", "mode", "window", "seconds", "1");
                var p = new JSONClass();
                p["tool"] = "engagement";
                p["arguments"] = a;
                Assert.True(VamMcpBridge.T_IsAsyncPending(w.Bridge.T_Dispatch(p, "win-5")));
                System.Collections.IEnumerator routine = w.Bridge.Stub_StartedCoroutines[0];
                for (int i = 0; i < 30 && routine.MoveNext(); i++) Time.frameCount += 1;   // 0.5 s
                w.Controller.Stub_Atoms["Her"].SetOn(false);
                for (int i = 0; i < 200000 && routine.MoveNext(); i++) Time.frameCount += 1;
                JSONNode c = w.Bridge.LastReply["content"];
                Assert.True(c["unreadableReads"].AsInt > 5, c.ToString(""));
                Assert.InRange(c["window"]["unreadableSeconds"].AsFloat, 0.4f, 0.56f);
                Assert.InRange(c["window"]["readSeconds"].AsFloat, 0.44f, 0.6f);
                Assert.Equal(1f, c["window"]["engagedFraction"].AsFloat, 3);
            }
        }

        [Theory]
        [InlineData("seconds")]
        [InlineData("hz")]
        [InlineData("captureRadius")]
        [InlineData("debounceSeconds")]
        [InlineData("reversalMin")]
        public void ANonFiniteNumberIsRefusedBeforeAnyWindowStarts(string arg)
        {
            // Review finding 6: NaN survives `<= 0` and `> max`; seconds=NaN never ends the loop.
            foreach (string bad in new[] { "NaN", "Infinity", "-Infinity" })
            {
                using (var w = new VamWorld())
                {
                    StageMale(w);
                    StageFemale(w, new Vector3(0, 0.05f, 0), new Vector3(0, 0.02f, 0));
                    JSONClass a = Args.Of("male", "Man", "receiver", "Her", "mode", "window");
                    a[arg] = bad;
                    var p = new JSONClass();
                    p["tool"] = "engagement";
                    p["arguments"] = a;
                    JSONNode r = w.Bridge.T_Dispatch(p, "win-6");
                    Assert.False(VamMcpBridge.T_IsAsyncPending(r), arg + "=" + bad);
                    Assert.Equal("bad_request", r["category"].Value);
                    Assert.Contains(arg, r["error"].Value);
                    Assert.Empty(w.Bridge.Stub_StartedCoroutines);
                }
            }
        }

        [Fact]
        public void ANonFiniteCaptureRadiusIsRefusedOnASingleReadToo()
        {
            using (var w = new VamWorld())
            {
                StageMale(w);
                StageFemale(w, new Vector3(0, 0.05f, 0), new Vector3(0, 0.02f, 0));
                JSONNode r = Read(w, "captureRadius", "NaN");
                Assert.Equal("bad_request", r["category"].Value);
            }
        }

        [Fact]
        public void JustPastTheTipButWithinTheRadiusIsStillNotEngaged()
        {
            // 5 mm beyond the tip, on the axis: lateral (to the clamped closest point) is 5 mm, under
            // the 12 mm capture radius -- yet the opening is not alongside the shaft, so NOT engaged.
            using (var w = new VamWorld())
            {
                StageMale(w);
                float y = 0.01f + L + 0.005f;
                StageFemale(w, new Vector3(0, y, 0), new Vector3(0, y - 0.03f, 0));
                JSONNode c = Read(w)["content"];
                Assert.True(c["lateral"].AsFloat < 0.012f);
                Assert.Equal("past-tip", c["clamped"].Value);
                Assert.False(c["engaged"].AsBool);
            }
        }

        [Fact]
        public void TheDefaultCaptureRadiusIsGen2sAsInToySerialController()
        {
            // Gen1 r = 0.010, Gen2 r = 0.012 (TSC: Radius = gen2Collider.radius). 11 mm off-axis is
            // engaged under Gen2's radius and would not be under Gen1's.
            using (var w = new VamWorld())
            {
                StageMale(w);
                StageFemale(w, new Vector3(0.011f, 0.05f, 0), new Vector3(0.011f, 0.02f, 0));
                JSONNode c = Read(w)["content"];
                Assert.Equal(0.012f, c["captureRadius"].AsFloat, 4);
                Assert.True(c["engaged"].AsBool);
            }
        }

        [Fact]
        public void TheCanalAngleIsReported()
        {
            using (var w = new VamWorld())
            {
                StageMale(w);
                // Canal pointing straight DOWN the shaft (opening above, deeper below): 180 deg from up.
                StageFemale(w, new Vector3(0, 0.05f, 0), new Vector3(0, 0.02f, 0));
                Assert.Equal(180f, Read(w)["content"]["angleDeg"].AsFloat, 1);
            }
        }

        [Fact]
        public void TheShaftReportsItsFourSegmentPoints()
        {
            // So a caller can check what was measured: base, gen2, gen3a, and the gen3b tip.
            using (var w = new VamWorld())
            {
                StageMale(w);
                StageFemale(w, new Vector3(0, 0.05f, 0), new Vector3(0, 0.02f, 0));
                JSONNode seg = Read(w)["content"]["shaft"]["segments"];
                Assert.Equal(4, seg.Count);
                Assert.Equal(0.01f, seg[0]["y"].AsFloat, 4);
                Assert.Equal(0.06f, seg[1]["y"].AsFloat, 4);
                Assert.Equal(0.10f, seg[2]["y"].AsFloat, 4);
                Assert.Equal(0.13f, seg[3]["y"].AsFloat, 4);
                Assert.Equal(0.01f, seg[3]["x"].AsFloat, 4);
            }
        }

        static void Ladder(VamWorld w, string uid, string name, bool? active)
        {
            // active == null stages a CollisionTrigger whose trigger is unreadable (null).
            var ct = new CollisionTrigger();
            if (active.HasValue) ct.trigger = new Trigger { active = active.Value };
            w.Controller.Stub_Atoms[uid].Stub_Storables[name] = ct;
        }

        [Fact]
        public void TheVaginaLadderReportsEachTriggersActiveFlagEntranceFirst()
        {
            using (var w = new VamWorld())
            {
                StageMale(w);
                StageFemale(w, new Vector3(0, 0.05f, 0), new Vector3(0, 0.02f, 0));
                // Staged out of order, with a mix, so an order or a constant flag cannot pass.
                Ladder(w, "Her", "DeepVaginaTrigger", true);
                Ladder(w, "Her", "LabiaTrigger", true);
                Ladder(w, "Her", "VaginaTrigger", false);
                Ladder(w, "Her", "DeeperVaginaTrigger", false);
                JSONNode lad = Read(w)["content"]["ladder"];
                Assert.Equal(4, lad.Count);
                Assert.Equal("LabiaTrigger", lad[0]["name"].Value);
                Assert.True(lad[0]["active"].AsBool);
                Assert.Equal("VaginaTrigger", lad[1]["name"].Value);
                Assert.False(lad[1]["active"].AsBool);
                Assert.Equal("DeepVaginaTrigger", lad[2]["name"].Value);
                Assert.True(lad[2]["active"].AsBool);
                Assert.Equal("DeeperVaginaTrigger", lad[3]["name"].Value);
                Assert.False(lad[3]["active"].AsBool);
                // Live 2026-11-12: with collisions off on either atom the ladder stays inactive at any
                // depth -- the reply must say so, or an all-false ladder reads as "not inside".
                Assert.Contains("collisions ON for BOTH", Read(w)["content"]["ladderMeans"].Value);
            }
        }

        [Fact]
        public void AnAbsentOrUnreadableLadderTriggerIsListedMissingNeverInactive()
        {
            using (var w = new VamWorld())
            {
                StageMale(w);
                StageFemale(w, new Vector3(0, 0.05f, 0), new Vector3(0, 0.02f, 0));
                Ladder(w, "Her", "LabiaTrigger", true);
                Ladder(w, "Her", "VaginaTrigger", null);   // a CollisionTrigger with no trigger
                // A storable under the id that is NOT a CollisionTrigger is not a ladder reading.
                w.Controller.Stub_Atoms["Her"].Stub_Storables["DeepVaginaTrigger"] = new JSONStorable();
                // DeeperVaginaTrigger: not registered at all.
                JSONNode c = Read(w)["content"];
                Assert.Equal(1, c["ladder"].Count);
                Assert.Equal("LabiaTrigger", c["ladder"][0]["name"].Value);
                JSONNode miss = c["ladderMissing"];
                Assert.Equal(3, miss.Count);
                Assert.Equal("VaginaTrigger", miss[0].Value);
                Assert.Equal("DeepVaginaTrigger", miss[1].Value);
                Assert.Equal("DeeperVaginaTrigger", miss[2].Value);
            }
        }

        [Fact]
        public void TheMouthLadderIsLipMouthThroat()
        {
            using (var w = new VamWorld())
            {
                StageMale(w);
                var her = new Atom { uid = "Her", type = "Person" };
                her.rigidbodies = new[]
                {
                    new Rigidbody { name = "LipTrigger", position = new Vector3(0, 0.05f, 0) },
                    new Rigidbody { name = "MouthTrigger", position = new Vector3(0, 0.02f, 0) },
                };
                w.Controller.Stub_Atoms["Her"] = her;
                Ladder(w, "Her", "ThroatTrigger", true);
                Ladder(w, "Her", "LipTrigger", false);
                Ladder(w, "Her", "MouthTrigger", true);
                JSONNode lad = Read(w, "opening", "mouth")["content"]["ladder"];
                Assert.Equal(3, lad.Count);
                Assert.Equal("LipTrigger", lad[0]["name"].Value);
                Assert.Equal("MouthTrigger", lad[1]["name"].Value);
                Assert.Equal("ThroatTrigger", lad[2]["name"].Value);
                Assert.True(lad[2]["active"].AsBool);
            }
        }

        static void StageReceiverPart(VamWorld w, string name, Vector3 pos)
        {
            var her = new Atom { uid = "Her", type = "Person" };
            her.rigidbodies = new[] { new Rigidbody { name = name, position = pos } };
            w.Controller.Stub_Atoms["Her"] = her;
        }

        [Fact]
        public void ACallerNamedLandmarkIsTheOpeningAndIsLabelledCallerChosen()
        {
            // VaM has no native anal trigger: the caller names a body part (spec), and the reply says
            // so. One point has no canal, so no canal or angle is invented.
            using (var w = new VamWorld())
            {
                StageMale(w);
                StageReceiverPart(w, "LGlute", new Vector3(0.003f, 0.07f, 0));
                JSONNode c = Read(w, "landmark", "LGlute")["content"];
                Assert.Equal(0.06f, c["alongShaft"].AsFloat, 4);
                Assert.Equal(0.003f, c["lateral"].AsFloat, 4);
                Assert.Equal("caller-chosen", c["opening"]["kind"].Value);
                Assert.Equal("LGlute", c["opening"]["landmark"].Value);
                // Absent from what the client receives -- not present as a zero vector or 0 degrees.
                string wire = c.ToString();
                Assert.DoesNotContain("canal", wire);
                Assert.DoesNotContain("angleDeg", wire);
                Assert.Equal(0, c["ladder"].Count);
                Assert.Equal(0, c["ladderMissing"].Count);
            }
        }

        [Fact]
        public void AnUnknownCallerLandmarkIsNotFound()
        {
            using (var w = new VamWorld())
            {
                StageMale(w);
                StageReceiverPart(w, "LGlute", new Vector3(0, 0.07f, 0));
                JSONNode r = Read(w, "landmark", "NoSuchPart");
                Assert.Equal("not_found", r["category"].Value);
                Assert.Contains("NoSuchPart", r["error"].Value);
                // A body part, not "VaM's own trigger": point the caller at where names come from.
                Assert.Contains("list_body_parts", r["error"].Value);
            }
        }

        [Fact]
        public void AnOpeningAndALandmarkTogetherIsABadRequest()
        {
            using (var w = new VamWorld())
            {
                StageMale(w);
                StageReceiverPart(w, "LGlute", new Vector3(0, 0.07f, 0));
                JSONNode r = Read(w, "landmark", "LGlute", "opening", "vagina");
                Assert.Equal("bad_request", r["category"].Value);
            }
        }

        // ---- window mode (mode=window): the coroutine that feeds EngagementWindow live readings ----

        /// <summary>Dispatch a window run and crank its coroutine; the stub clock is frameCount/60.</summary>
        static JSONNode RunWindow(VamWorld w, params object[] extra)
        {
            JSONClass a = Args.Of("male", "Man", "receiver", "Her", "mode", "window");
            for (int i = 0; i + 1 < extra.Length; i += 2)
                a[(string)extra[i]] = System.Convert.ToString(
                    extra[i + 1], System.Globalization.CultureInfo.InvariantCulture);
            var p = new JSONClass();
            p["tool"] = "engagement";
            p["arguments"] = a;
            JSONNode immediate = w.Bridge.T_Dispatch(p, "win-1");
            Assert.True(VamMcpBridge.T_IsAsyncPending(immediate), immediate.ToString(""));
            System.Collections.IEnumerator routine = w.Bridge.Stub_StartedCoroutines[0];
            for (int i = 0; i < 200000 && routine.MoveNext(); i++) Time.frameCount += 1;
            // The deferred reply answers the frame that asked for it (Task 9 step 3: the op
            // registry hands each handler its request id); any other id is a reply the hub drops.
            Assert.Equal(1, w.Bridge.ReplyCountFor("win-1"));
            return w.Bridge.LastReply;
        }

        static Rigidbody Labia(VamWorld w)
        {
            foreach (Rigidbody rb in w.Controller.Stub_Atoms["Her"].rigidbodies)
                if (rb.name == "LabiaTrigger") return rb;
            return null;
        }

        [Fact]
        public void AWindowReportsTheAnalysisTheLastReadingAndTheAchievedRate()
        {
            using (var w = new VamWorld())
            {
                StageMale(w);
                StageFemale(w, new Vector3(0, 0.05f, 0), new Vector3(0, 0.02f, 0));
                JSONNode c = RunWindow(w, "seconds", 1f)["content"];
                Assert.True(c["samples"].AsInt > 5, c.ToString(""));
                Assert.Equal(1f, c["window"]["engagedFraction"].AsFloat, 3);
                Assert.Equal(L - 0.04f, c["window"]["depthMin"].AsFloat, 4);
                Assert.Equal(L - 0.04f, c["last"]["depth"].AsFloat, 4);
                Assert.True(c["achievedHz"].AsFloat > 0f);
                Assert.Equal("window", c["mode"].Value);
            }
        }

        [Fact]
        public void AnOpeningTravellingAlongTheShaftShowsTheDepthRangeItCovered()
        {
            using (var w = new VamWorld())
            {
                StageMale(w);
                StageFemale(w, new Vector3(0, 0.05f, 0), new Vector3(0, 0.02f, 0));
                // Toward the base at 20 mm/s for 1 s: t 0.04 -> 0.02, so depth L-0.04 -> L-0.02.
                Labia(w).velocity = new Vector3(0, -0.02f, 0);
                JSONNode win = RunWindow(w, "seconds", 1f)["content"]["window"];
                Assert.Equal(L - 0.04f, win["depthMin"].AsFloat, 4);
                // The last 20 Hz reading lands up to one interval (0.05 s = 1 mm here) before the
                // window closes: the max is the deepest READING, not the analytic end value.
                Assert.InRange(win["depthMax"].AsFloat, L - 0.021f, L - 0.0199f);
            }
        }

        [Fact]
        public void AnOpeningLeavingTheAxisAndStayingOffIsOnePullOut()
        {
            using (var w = new VamWorld())
            {
                StageMale(w);
                StageFemale(w, new Vector3(0, 0.05f, 0), new Vector3(0, 0.02f, 0));
                // Sideways at 50 mm/s: lateral passes the 12 mm capture radius at ~0.24 s.
                Labia(w).velocity = new Vector3(0.05f, 0, 0);
                JSONNode win = RunWindow(w, "seconds", 1f)["content"]["window"];
                Assert.Equal(1, win["pullOuts"].AsInt);
                Assert.InRange(win["engagedFraction"].AsFloat, 0.20f, 0.28f);
            }
        }

        [Fact]
        public void TheDebounceAndReversalThresholdDefaultAndAreTheCallersWhenGiven()
        {
            using (var w = new VamWorld())
            {
                StageMale(w);
                StageFemale(w, new Vector3(0, 0.05f, 0), new Vector3(0, 0.02f, 0));
                JSONNode d = RunWindow(w, "seconds", 0.5f)["content"]["window"];
                Assert.Equal(0.15f, d["debounceSeconds"].AsFloat, 4);
                Assert.Equal(0.003f, d["reversalMinM"].AsFloat, 4);
            }
            using (var w = new VamWorld())
            {
                StageMale(w);
                StageFemale(w, new Vector3(0, 0.05f, 0), new Vector3(0, 0.02f, 0));
                JSONNode g = RunWindow(w, "seconds", 0.5f, "debounceSeconds", 0.4f, "reversalMin", 0.01f)
                    ["content"]["window"];
                Assert.Equal(0.4f, g["debounceSeconds"].AsFloat, 4);
                Assert.Equal(0.01f, g["reversalMinM"].AsFloat, 4);
            }
        }

        [Fact]
        public void AWindowIsCappedAtTheSamplersTwentySeconds()
        {
            using (var w = new VamWorld())
            {
                StageMale(w);
                StageFemale(w, new Vector3(0, 0.05f, 0), new Vector3(0, 0.02f, 0));
                JSONNode c = RunWindow(w, "seconds", 60f, "hz", 2f)["content"];
                Assert.Equal(20f, c["cappedTo"].AsFloat, 3);
                Assert.InRange(c["window"]["windowSeconds"].AsFloat, 19f, 20.1f);
            }
        }

        [Fact]
        public void AWindowWithMissingLandmarksFailsAtOnceNotAfterTheWindow()
        {
            using (var w = new VamWorld())
            {
                StageMale(w);
                w.Controller.Stub_Atoms["Her"] = new Atom { uid = "Her", type = "Person" };
                var a = Args.Of("male", "Man", "receiver", "Her", "mode", "window", "seconds", "5");
                var p = new JSONClass();
                p["tool"] = "engagement";
                p["arguments"] = a;
                JSONNode r = w.Bridge.T_Dispatch(p, "win-2");
                Assert.False(VamMcpBridge.T_IsAsyncPending(r));
                Assert.Equal("not_found", r["category"].Value);
                Assert.Empty(w.Bridge.Stub_StartedCoroutines);
            }
        }

        [Fact]
        public void ALadderTriggerTurningUnreadableMidWindowStopsCreditingTime()
        {
            // Active throughout, but its Trigger goes null halfway: the second half is NOT credited
            // as active (nor silently as inactive -- that reading carries no ladder at all).
            using (var w = new VamWorld())
            {
                StageMale(w);
                StageFemale(w, new Vector3(0, 0.05f, 0), new Vector3(0, 0.02f, 0));
                Ladder(w, "Her", "LabiaTrigger", true);
                var ct = (CollisionTrigger)w.Controller.Stub_Atoms["Her"].Stub_Storables["LabiaTrigger"];
                JSONClass a = Args.Of("male", "Man", "receiver", "Her", "mode", "window", "seconds", "1");
                var p = new JSONClass();
                p["tool"] = "engagement";
                p["arguments"] = a;
                Assert.True(VamMcpBridge.T_IsAsyncPending(w.Bridge.T_Dispatch(p, "win-4")));
                System.Collections.IEnumerator routine = w.Bridge.Stub_StartedCoroutines[0];
                for (int i = 0; i < 30 && routine.MoveNext(); i++) Time.frameCount += 1;   // 0.5 s
                ct.trigger = null;
                for (int i = 0; i < 200000 && routine.MoveNext(); i++) Time.frameCount += 1;
                JSONNode c = w.Bridge.LastReply["content"];
                JSONNode lt = c["window"]["ladderTime"];
                Assert.Equal("LabiaTrigger", lt[0]["name"].Value);
                Assert.InRange(lt[0]["activeFraction"].AsFloat, 0.45f, 0.56f);
                // An unread ladder and an inactive one both credit zero, so the reply must SAY which:
                // ~10 of the ~20 readings at 20 Hz had no ladder.
                Assert.InRange(c["ladderUnreadableReads"].AsInt, 8, 12);
            }
        }

        [Fact]
        public void ABatchRefusesEngagementInEitherShapeBeforeAnyCoroutineStarts()
        {
            // D-039: the published route is sample's engagement metric, never a batch member. The wire
            // op is sync for a single read and ASYNC for mode=window (the `transform` precedent), so
            // the bridge's independent allow-list keeps it out entirely.
            using (var w = new VamWorld())
            {
                StageMale(w);
                StageFemale(w, new Vector3(0, 0.05f, 0), new Vector3(0, 0.02f, 0));
                var ops = new JSONArray();
                var single = new JSONClass();
                single["tool"] = "engagement";
                single["arguments"] = Args.Of("male", "Man", "receiver", "Her");
                ops.Add(single);
                var win = new JSONClass();
                win["tool"] = "engagement";
                win["arguments"] = Args.Of("male", "Man", "receiver", "Her", "mode", "window");
                ops.Add(win);
                var p = new JSONClass();
                p["tool"] = "batch";
                var a = new JSONClass();
                a["ops"] = ops;
                p["arguments"] = a;
                JSONNode results = w.Bridge.T_Dispatch(p, "b-1")["content"]["ops"];
                Assert.Equal("not_batchable", results[0]["result"]["category"].Value);
                Assert.Equal("not_batchable", results[1]["result"]["category"].Value);
                Assert.Empty(w.Bridge.Stub_StartedCoroutines);
            }
        }

        // ---- D-039: the published route is `sample` with metric=engagement (atom = male, atomB =
        // receiver), which runs the window. ----

        static JSONNode RunSampleMetric(VamWorld w, params object[] extra)
        {
            JSONClass a = Args.Of("atom", "Man", "atomB", "Her", "metric", "engagement");
            for (int i = 0; i + 1 < extra.Length; i += 2)
                a[(string)extra[i]] = System.Convert.ToString(
                    extra[i + 1], System.Globalization.CultureInfo.InvariantCulture);
            var p = new JSONClass();
            p["tool"] = "sample";
            p["arguments"] = a;
            JSONNode immediate = w.Bridge.T_Dispatch(p, "s-1");
            if (!VamMcpBridge.T_IsAsyncPending(immediate)) return immediate;
            System.Collections.IEnumerator routine = w.Bridge.Stub_StartedCoroutines[0];
            for (int i = 0; i < 200000 && routine.MoveNext(); i++) Time.frameCount += 1;
            Assert.Equal(1, w.Bridge.ReplyCountFor("s-1"));   // answers the frame that asked
            return w.Bridge.LastReply;
        }

        [Fact]
        public void SampleWithTheEngagementMetricRunsTheWindowOnAtomAndAtomB()
        {
            using (var w = new VamWorld())
            {
                StageMale(w);
                StageFemale(w, new Vector3(0, 0.05f, 0), new Vector3(0, 0.02f, 0));
                JSONNode c = RunSampleMetric(w, "seconds", 0.5f, "debounceSeconds", 0.3f)["content"];
                Assert.Equal("window", c["mode"].Value);
                Assert.Equal(1f, c["window"]["engagedFraction"].AsFloat, 3);
                Assert.Equal(0.3f, c["window"]["debounceSeconds"].AsFloat, 4);
                Assert.Equal(L - 0.04f, c["last"]["depth"].AsFloat, 4);
                Assert.Equal("engagement Man -> Her", c["source"].Value);
            }
        }

        [Fact]
        public void TheEngagementMetricCarriesTheReadArgumentsThrough()
        {
            using (var w = new VamWorld())
            {
                StageMale(w);
                StageReceiverPart(w, "LGlute", new Vector3(0.003f, 0.07f, 0));
                JSONNode last = RunSampleMetric(w, "seconds", 0.2f, "landmark", "LGlute", "captureRadius", 0.002f)
                    ["content"]["last"];
                Assert.Equal("caller-chosen", last["opening"]["kind"].Value);
                Assert.Equal(0.002f, last["captureRadius"].AsFloat, 4);
                Assert.False(last["engaged"].AsBool);   // 3 mm off-axis > 2 mm capture radius
            }
        }

        [Fact]
        public void EveryWindowArgumentIsCarriedThroughTheMetric()
        {
            using (var w = new VamWorld())
            {
                StageMale(w);
                var her = new Atom { uid = "Her", type = "Person" };
                her.rigidbodies = new[]
                {
                    new Rigidbody { name = "LipTrigger", position = new Vector3(0, 0.05f, 0) },
                    new Rigidbody { name = "MouthTrigger", position = new Vector3(0, 0.02f, 0) },
                };
                w.Controller.Stub_Atoms["Her"] = her;
                JSONNode c = RunSampleMetric(w, "opening", "mouth", "seconds", 0.5f, "hz", 7f,
                                             "clock", "sim", "reversalMin", 0.009f)["content"];
                Assert.Equal("mouth", c["last"]["opening"]["kind"].Value);
                Assert.InRange(c["window"]["windowSeconds"].AsFloat, 0.4f, 0.51f);
                Assert.Equal(7f, c["hzRequested"].AsFloat, 3);
                Assert.Equal("sim", c["clock"].Value);
                Assert.Equal(0.009f, c["window"]["reversalMinM"].AsFloat, 4);
            }
        }

        [Fact]
        public void TheEngagementMetricNeedsBothAtoms()
        {
            using (var w = new VamWorld())
            {
                StageMale(w);
                var p = new JSONClass();
                p["tool"] = "sample";
                p["arguments"] = Args.Of("atom", "Man", "metric", "engagement");
                JSONNode r = w.Bridge.T_Dispatch(p, "s-2");
                Assert.Equal("bad_request", r["category"].Value);
                Assert.Contains("atomB", r["error"].Value);
                Assert.Empty(w.Bridge.Stub_StartedCoroutines);
            }
        }

        [Fact]
        public void AnUnknownMetricIsRefusedNotIgnored()
        {
            using (var w = new VamWorld())
            {
                StageMale(w);
                StageFemale(w, new Vector3(0, 0.05f, 0), new Vector3(0, 0.02f, 0));
                JSONNode r = RunSampleMetric(w, "metric", "penetration");
                Assert.Equal("bad_request", r["category"].Value);
                Assert.Contains("penetration", r["error"].Value);
            }
        }

        [Fact]
        public void TheEngagementMetricIsASampleWindowOnlyNotAWaitOrAHold()
        {
            // wait_until_stable / wait_until / hold need ONE scalar; the engagement window has many.
            using (var w = new VamWorld())
            {
                StageMale(w);
                StageFemale(w, new Vector3(0, 0.05f, 0), new Vector3(0, 0.02f, 0));
                foreach (string[] extra in new[]
                {
                    new[] { "untilStable", "true", "tolerance", "0.001" },
                    new[] { "mode", "until", "op", "lt", "value", "0.05" },
                    new[] { "mode", "hold" },
                })
                {
                    JSONClass a = Args.Of("atom", "Man", "atomB", "Her", "metric", "engagement");
                    for (int i = 0; i + 1 < extra.Length; i += 2) a[extra[i]] = extra[i + 1];
                    var p = new JSONClass();
                    p["tool"] = "sample";
                    p["arguments"] = a;
                    JSONNode r = w.Bridge.T_Dispatch(p, "s-3");
                    Assert.Equal("bad_request", r["category"].Value);
                }
                Assert.Empty(w.Bridge.Stub_StartedCoroutines);
            }
        }

        [Fact]
        public void AWindowRejectsAnUnknownClock()
        {
            using (var w = new VamWorld())
            {
                StageMale(w);
                StageFemale(w, new Vector3(0, 0.05f, 0), new Vector3(0, 0.02f, 0));
                var a = Args.Of("male", "Man", "receiver", "Her", "mode", "window", "clock", "wall");
                var p = new JSONClass();
                p["tool"] = "engagement";
                p["arguments"] = a;
                Assert.Equal("bad_request", w.Bridge.T_Dispatch(p, "win-3")["category"].Value);
            }
        }

        [Fact]
        public void AMissingShaftColliderIsNotFoundNeverAZero()
        {
            using (var w = new VamWorld())
            {
                w.Controller.Stub_Atoms["Man"] = new Atom { uid = "Man", type = "Person" };
                StageFemale(w, new Vector3(0, 0.05f, 0), new Vector3(0, 0.02f, 0));
                JSONNode r = Read(w);
                Assert.Equal("not_found", r["category"].Value);
                Assert.Contains("AutoColliderGen1Hard", r["error"].Value);
            }
        }

        [Fact]
        public void AMissingOpeningTriggerIsNotFoundNeverAZero()
        {
            using (var w = new VamWorld())
            {
                StageMale(w);
                w.Controller.Stub_Atoms["Her"] = new Atom { uid = "Her", type = "Person" };
                JSONNode r = Read(w);
                Assert.Equal("not_found", r["category"].Value);
                Assert.Contains("LabiaTrigger", r["error"].Value);
            }
        }
    }
}
