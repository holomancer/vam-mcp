// SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
// A storable's WHOLE JSON, read and restored through VaM's own JSONStorable.GetJSON /
// RestoreFromJSON (+ LateRestoreFromJSON, which VaM runs after a restore pass). It is the route to
// data that lives in JSON rather than params: trigger actions, Timeline's animation blob,
// AnimationPattern steps. Restore is VERIFIED: the storable is re-read and every key the caller
// sent is compared. A scalar that did not take, or a key VaM did not keep, is named and the reply
// says complete:false; a nested value VaM stored differently is notCompared, with the first
// mismatching path. Keys the caller did not send are LEFT ALONE by default
// (setMissingToDefault=false): VaM's `true` would reset them.
using SimpleJSON;
using Xunit;

namespace VamMcp.Tests
{
    public class StorableJsonTests
    {
        static JSONStorable Stage(VamWorld w)
        {
            var atom = w.AddPerson("Box", "control");
            var st = new JSONStorable();
            st.Stub_SetStoreId("trigger");
            st.containingAtom = atom;
            atom.Stub_Storables["trigger"] = st;
            st.Stub_Json["id"] = "trigger";
            st.Stub_Json["enabled"] = "true";
            st.Stub_Json["label"] = "Push";
            return st;
        }

        static JSONNode Op(VamWorld w, JSONClass args)
        {
            var p = new JSONClass();
            p["tool"] = "storable_json";
            p["arguments"] = args;
            return w.Bridge.T_Dispatch(p, "req-1");
        }

        [Fact]
        public void GetReturnsTheStorablesJson()
        {
            using (var w = new VamWorld())
            {
                Stage(w);
                JSONNode r = Op(w, Args.Of("mode", "get", "atom", "Box", "storable", "trigger"));
                Assert.True(r["ok"].AsBool, r.ToString(""));
                Assert.Equal("Push", r["content"]["json"]["label"].Value);
            }
        }

        [Fact]
        public void RestoreAppliesAndConfirmsEveryScalarKey()
        {
            using (var w = new VamWorld())
            {
                JSONStorable st = Stage(w);
                var args = Args.Of("mode", "restore", "atom", "Box", "storable", "trigger");
                var json = new JSONClass();
                json["label"] = "Pull";
                args["json"] = json;

                JSONNode r = Op(w, args);

                Assert.True(r["ok"].AsBool, r.ToString(""));
                Assert.Equal("Pull", st.Stub_Json["label"].Value);
                Assert.True(r["content"]["complete"].AsBool);
                Assert.Equal("true", st.Stub_Json["enabled"].Value);   // NOT reset to a default
                Assert.True(st.Stub_LateRestoreCalls > 0);
            }
        }

        [Fact]
        public void AKeyVaMIgnoredIsNamedAndTheRestoreIsIncomplete()
        {
            using (var w = new VamWorld())
            {
                JSONStorable st = Stage(w);
                st.Stub_IgnoredKeys.Add("label");
                var args = Args.Of("mode", "restore", "atom", "Box", "storable", "trigger");
                var json = new JSONClass();
                json["label"] = "Pull";
                args["json"] = json;

                JSONNode r = Op(w, args);

                Assert.True(r["ok"].AsBool, r.ToString(""));
                Assert.False(r["content"]["complete"].AsBool);
                Assert.Equal("label", r["content"]["notApplied"][0].Value);
            }
        }

        [Fact]
        public void RestoreWithoutJsonIsABadRequest()
        {
            using (var w = new VamWorld())
            {
                Stage(w);
                JSONNode r = Op(w, Args.Of("mode", "restore", "atom", "Box", "storable", "trigger"));
                Assert.Equal("bad_request", r["category"].Value);
            }
        }

        [Fact]
        public void AnUnknownStorableIsNotFound()
        {
            using (var w = new VamWorld())
            {
                Stage(w);
                JSONNode r = Op(w, Args.Of("mode", "get", "atom", "Box", "storable", "nope"));
                Assert.False(r["ok"].AsBool);
            }
        }

        // --- nested values -----------------------------------------------------------------------
        // Nested values are compared as a SUBSET: what was sent must be there, and VaM may add its
        // own fields. Without the comparison, a restore of only nested keys (a PluginManager's
        // plugins, a trigger's actions) would report applied:0, which reads as "nothing happened",
        // even when VaM took every one.

        static JSONNode Restore(VamWorld w, string json)
        {
            var args = Args.Of("mode", "restore", "atom", "Box", "storable", "trigger");
            args["json"] = JSON.Parse(json);
            return Op(w, args);
        }

        [Fact]
        public void ANestedValueVaMTookCountsAsApplied()
        {
            using (var w = new VamWorld())
            {
                Stage(w);

                JSONNode r = Restore(w, "{\"plugins\":{\"plugin#0\":\"A.B.1:/x.cs\"}}");

                Assert.True(r["ok"].AsBool, r.ToString(""));
                Assert.Equal(1, r["content"]["applied"].AsInt);
                Assert.Equal(1, r["content"]["restored"].AsInt);
                Assert.Equal(0, r["content"]["notCompared"].Count);
                Assert.True(r["content"]["complete"].AsBool);
            }
        }

        [Fact]
        public void FieldsVaMAddsToANestedValueDoNotUnconfirmIt()
        {
            // TriggerAction.GetJSON writes a "name" the caller did not send, and Trigger.GetJSON
            // writes all three action arrays.
            using (var w = new VamWorld())
            {
                JSONStorable st = Stage(w);
                st.Stub_AfterRestore = j =>
                {
                    j["startActions"][0]["name"] = "A_receiver";
                    j["endActions"] = new JSONArray();
                };

                JSONNode r = Restore(w, "{\"startActions\":[{\"receiver\":\"X\"}]}");

                Assert.Equal(1, r["content"]["applied"].AsInt);
                Assert.Equal(0, r["content"]["notCompared"].Count);
            }
        }

        [Fact]
        public void ADefaultVaMLeavesOutIsNamedWithItsPathAndCompleteStaysTrue()
        {
            // JSONStorableBool.StoreJSON writes only a NON-default value, so a sent "enabled": true
            // reads back absent. That is not a failed restore: the reply names the path so the
            // agent can tell an omitted default from a dropped action.
            using (var w = new VamWorld())
            {
                JSONStorable st = Stage(w);
                st.Stub_AfterRestore = j => j["startActions"] = JSON.Parse("[{\"receiver\":\"X\"}]");

                JSONNode r = Restore(w,
                    "{\"startActions\":[{\"receiver\":\"X\",\"enabled\":\"true\"}]}");

                Assert.Equal("startActions", r["content"]["notCompared"][0].Value);
                Assert.Equal("startActions[0].enabled: missing", r["content"]["mismatches"]["startActions"].Value);
                Assert.Contains("default", r["content"]["note"].Value);
                Assert.True(r["content"]["complete"].AsBool);
            }
        }

        [Fact]
        public void AFloatVaMReformatsInsideANestedValueIsConfirmed()
        {
            using (var w = new VamWorld())
            {
                JSONStorable st = Stage(w);
                st.Stub_AfterRestore = j => j["blob"]["v"] = "0.5";

                JSONNode r = Restore(w, "{\"blob\":{\"v\":\"0.50\"}}");

                Assert.Equal(1, r["content"]["applied"].AsInt);
                Assert.Equal(0, r["content"]["notCompared"].Count);
            }
        }

        [Theory]
        [InlineData("changed")]   // VaM stored another value
        [InlineData("dropped")]   // VaM dropped an entry of the array
        public void ANestedValueVaMStoredDifferentlyIsNamedNotCounted(string how)
        {
            using (var w = new VamWorld())
            {
                JSONStorable st = Stage(w);
                st.Stub_AfterRestore = how == "changed"
                    ? (System.Action<JSONClass>)(j => j["startActions"][0]["name"] = "b")
                    : (j => j["startActions"] = new JSONArray());

                JSONNode r = Restore(w, "{\"startActions\":[{\"receiver\":\"X\",\"name\":\"a\"}]}");

                Assert.Equal(0, r["content"]["applied"].AsInt);
                Assert.Equal("startActions", r["content"]["notCompared"][0].Value);
                Assert.Contains("mode get", r["content"]["note"].Value);
                Assert.True(r["content"]["complete"].AsBool);   // notCompared never fails complete
            }
        }

        [Fact]
        public void AnArrayVaMShortenedIsNotConfirmed()
        {
            // An out-of-range index reads as SimpleJSON's lazy node, which == calls null, so the
            // array's length must decide.
            using (var w = new VamWorld())
            {
                JSONStorable st = Stage(w);
                st.Stub_AfterRestore = j => j["startActions"] = JSON.Parse("[{\"receiver\":\"X\"}]");

                JSONNode r = Restore(w,
                    "{\"startActions\":[{\"receiver\":\"X\"},{\"receiver\":\"Y\"}]}");

                Assert.Equal("startActions", r["content"]["notCompared"][0].Value);
                Assert.Contains("2", r["content"]["mismatches"]["startActions"].Value);
            }
        }

        [Theory]
        [InlineData("{\"blob\":{\"v\":\"5\"}}", "Infinity", false)]      // a finite number
        [InlineData("{\"blob\":{\"v\":\"-Infinity\"}}", "Infinity", false)]
        [InlineData("{\"blob\":{\"v\":\"007\"}}", "7", false)]           // text, not a float
        [InlineData("{\"blob\":{\"v\":\"1000000.0\"}}", "1000001", false)]
        [InlineData("{\"blob\":{\"v\":\"5\"}}", " 5", false)]
        [InlineData("{\"blob\":{\"v\":\"0.5\"}}", " 0.5", false)]        // no whitespace, even float-shaped
        [InlineData("{\"blob\":{\"v\":\"Infinity.0\"}}", "Infinity", false)]
        [InlineData("{\"blob\":{\"v\":\"0.50\"}}", "0.5", true)]
        [InlineData("{\"blob\":{\"v\":\"1.0\"}}", "1", true)]
        [InlineData("{\"blob\":{\"v\":\"True\"}}", "true", true)]         // a bool in another case
        [InlineData("{\"blob\":{\"v\":\"1\"}}", "true", false)]
        public void NestedScalarsCompareAsVaMStoresThem(string sent, string stored, bool confirmed)
        {
            using (var w = new VamWorld())
            {
                JSONStorable st = Stage(w);
                st.Stub_AfterRestore = j => j["blob"]["v"] = stored;

                JSONNode r = Restore(w, sent);

                Assert.Equal(confirmed ? 1 : 0, r["content"]["applied"].AsInt);
                Assert.Equal(confirmed ? 0 : 1, r["content"]["notCompared"].Count);
            }
        }

        [Fact]
        public void ANestedObjectVaMHoldsAsTextIsNotConfirmed()
        {
            using (var w = new VamWorld())
            {
                JSONStorable st = Stage(w);
                st.Stub_AfterRestore = j => j["blob"] = "x";

                JSONNode r = Restore(w, "{\"blob\":{\"v\":\"1\"}}");

                Assert.Equal("blob", r["content"]["notCompared"][0].Value);
            }
        }

        [Fact]
        public void ATopLevelFloatVaMReformatsIsApplied()
        {
            // A top-level scalar takes the same comparison (a client's 1.0 reads back "1").
            using (var w = new VamWorld())
            {
                JSONStorable st = Stage(w);
                st.Stub_AfterRestore = j => j["scale"] = "1";

                JSONNode r = Restore(w, "{\"scale\":\"1.0\"}");

                Assert.Equal(1, r["content"]["applied"].AsInt);
                Assert.True(r["content"]["complete"].AsBool);
            }
        }

        [Fact]
        public void ATopLevelTextWhereVaMHoldsAnObjectIsNotApplied()
        {
            using (var w = new VamWorld())
            {
                JSONStorable st = Stage(w);
                st.Stub_AfterRestore = j => j["label"] = new JSONClass();

                JSONNode r = Restore(w, "{\"label\":\"\"}");

                Assert.Equal("label", r["content"]["notApplied"][0].Value);
                Assert.False(r["content"]["complete"].AsBool);
            }
        }

        [Fact]
        public void TheCountsAddUpAcrossAppliedNotAppliedAndNotCompared()
        {
            using (var w = new VamWorld())
            {
                JSONStorable st = Stage(w);
                st.Stub_IgnoredKeys.Add("label");
                st.Stub_AfterRestore = j => j["blob"]["v"] = "2";

                JSONNode r = Restore(w,
                    "{\"label\":\"Pull\",\"blob\":{\"v\":\"1\"},\"other\":{\"v\":\"1\"}}");

                Assert.Equal(3, r["content"]["restored"].AsInt);
                Assert.Equal(1, r["content"]["applied"].AsInt);
                Assert.Equal(1, r["content"]["notApplied"].Count);
                Assert.Equal(1, r["content"]["notCompared"].Count);
            }
        }

        [Fact]
        public void ANestedKeyVaMDidNotKeepAtAllIsNotApplied()
        {
            using (var w = new VamWorld())
            {
                JSONStorable st = Stage(w);
                st.Stub_IgnoredKeys.Add("plugins");

                JSONNode r = Restore(w, "{\"plugins\":{\"plugin#0\":\"A.B.1:/x.cs\"}}");

                Assert.Equal(0, r["content"]["applied"].AsInt);
                Assert.Equal("plugins", r["content"]["notApplied"][0].Value);
                Assert.False(r["content"]["complete"].AsBool);
            }
        }
    }
}
