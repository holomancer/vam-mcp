// The character a Person wears, and its UV set. UVname is a field of DAZCharacter and on NO
// storable, so no param read reaches it; worn_items, the read of a Person's appearance, reports it.
// It matters to a plugin that grafts onto the body and needs a Base Female UV: VaM's default female
// skin has UV Olympia.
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
                // An unread field is absent, never a default that looks like a reading.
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
