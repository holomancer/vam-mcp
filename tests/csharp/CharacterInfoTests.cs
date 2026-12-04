// G-037 item 2: the character a Person wears, and its UV set. UVname is on NO storable (a real
// DAZCharacter field), and VaM's default female skin is UV Olympia, not Base Female -- the real cause
// of an AltFuta graft seam once (live 2026-07-19). worn_items is the Person-appearance read, so the
// character rides on it.
using SimpleJSON;
using Xunit;

namespace VamMcp.Tests
{
    public class CharacterInfoTests
    {
        static DAZCharacterSelector Person(VamWorld w)
        {
            var atom = new Atom { uid = "Person", type = "Person" };
            var dcs = new DAZCharacterSelector();
            atom.Stub_Storables["geometry"] = dcs;
            w.Controller.Stub_Atoms["Person"] = atom;
            return dcs;
        }

        [Fact]
        public void WornItemsReportsTheCharacterAndItsUv()
        {
            using (var w = new VamWorld())
            {
                DAZCharacterSelector dcs = Person(w);
                dcs.gender = DAZCharacterSelector.Gender.Female;
                dcs.selectedCharacter = new DAZCharacter
                {
                    displayName = "Female 1", UVname = "Olympia", isMale = false,
                };
                dcs.Stub_BoolParams["useMaleMorphsOnFemale"] = new JSONStorableBool { val = true };

                JSONNode ch = w.Bridge.T_WornItemsOp(Args.Of("atom", "Person"))["content"]["character"];

                Assert.Equal("Female 1", ch["name"].Value);
                Assert.Equal("Olympia", ch["uvName"].Value);
                Assert.False(ch["isMale"].AsBool);
                Assert.True(ch["useMaleMorphsOnFemale"].AsBool);
            }
        }

        [Fact]
        public void WornItemsReportsVaMsOwnGender()
        {
            using (var w = new VamWorld())
            {
                DAZCharacterSelector dcs = Person(w);
                dcs.gender = DAZCharacterSelector.Gender.Male;
                dcs.selectedCharacter = new DAZCharacter
                {
                    displayName = "Male Custom", UVname = "Base Male", isMale = true,
                };

                JSONNode ch = w.Bridge.T_WornItemsOp(Args.Of("atom", "Person"))["content"]["character"];

                Assert.Equal("male", ch["gender"].Value);
                Assert.True(ch["isMale"].AsBool);
                Assert.Equal("Base Male", ch["uvName"].Value);
            }
        }

        [Fact]
        public void NoSelectedCharacterIsSaidNotFaked()
        {
            using (var w = new VamWorld())
            {
                Person(w);

                JSONNode ch = w.Bridge.T_WornItemsOp(Args.Of("atom", "Person"))["content"]["character"];

                Assert.Equal("", ch["name"].Value);
                Assert.Contains("no character", ch["note"].Value);
                // G-02: an unread field is absent, never a default that looks like a reading.
                Assert.Null(ch["uvName"] as JSONData);
            }
        }

        [Fact]
        public void AnUnreadableMaleMorphSettingIsAbsentNotFalse()
        {
            using (var w = new VamWorld())
            {
                DAZCharacterSelector dcs = Person(w);
                dcs.selectedCharacter = new DAZCharacter { displayName = "F", UVname = "Base Female" };

                JSONNode ch = w.Bridge.T_WornItemsOp(Args.Of("atom", "Person"))["content"]["character"];

                Assert.Null(ch["useMaleMorphsOnFemale"] as JSONData);
                Assert.Equal("Base Female", ch["uvName"].Value);
            }
        }
    }
}
