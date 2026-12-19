// Unit tier for colour parsing/conversion and url path scoping.
//
// Colour maths that only ever runs live is colour maths nobody has checked -- which is why the
// RGB<->HSV conversion is hand-rolled rather than delegated to UnityEngine.Color, and why it is
// exercised here against known-answer values instead of against itself.
using VamMcp;

namespace VamMcp.Tests
{
    public class ColorParsingTests
    {
        static (float h, float s, float v) Parse(string raw)
        {
            HSVColor hsv;
            string why;
            Assert.True(VamMcpBridge.T_TryParseColor(raw, out hsv, out why), why);
            return (hsv.H, hsv.S, hsv.V);
        }

        [Theory]
        // Known answers, not values re-derived from the implementation.
        [InlineData("#FF0000", 0.0, 1.0, 1.0)]      // red
        [InlineData("#00FF00", 1.0 / 3.0, 1.0, 1.0)]  // green
        [InlineData("#0000FF", 2.0 / 3.0, 1.0, 1.0)]  // blue
        [InlineData("#FFFFFF", 0.0, 0.0, 1.0)]      // white: no hue, no saturation
        [InlineData("#000000", 0.0, 0.0, 0.0)]      // black
        [InlineData("#808080", 0.0, 0.0, 0.5019608)]  // mid grey: value only
        // EACH component as the largest, with the other two different. Primaries and greys alone
        // cannot detect a wrong formula: pure green has r == b == 0, so (b-r) and (r-b) agree
        // there. Expected values computed with Python's colorsys -- an INDEPENDENT implementation,
        // not read back from the code under test.
        [InlineData("#40FF80", 0.389180, 0.749020, 1.0)]  // max = GREEN, r != b
        [InlineData("#FF8040", 0.055846, 0.749020, 1.0)]  // max = RED,   g != b
        [InlineData("#8040FF", 0.722513, 0.749020, 1.0)]  // max = BLUE,  r != g
        public void HexParsesToTheRightHsv(string hex, double h, double s, double v)
        {
            var got = Parse(hex);
            Assert.Equal(h, got.h, 4);
            Assert.Equal(s, got.s, 4);
            Assert.Equal(v, got.v, 4);
        }

        [Fact]
        public void HexWorksWithOrWithoutTheHash()
        {
            Assert.Equal(Parse("#FF0000"), Parse("FF0000"));
        }

        [Fact]
        public void FloatTripletsAndByteTripletsBothWork()
        {
            // 0-1 and 0-255 are both idiomatic and indistinguishable at a glance, so the range is
            // INFERRED: any component above 1 means bytes were meant.
            Assert.Equal(Parse("#FF0000"), Parse("1,0,0"));
            Assert.Equal(Parse("#FF0000"), Parse("255,0,0"));
            Assert.Equal(Parse("#0000FF"), Parse("0, 0, 255"));
        }

        [Fact]
        public void OneOneOneIsWhiteNotNearlyBlack()
        {
            // The documented edge of the range inference, pinned so it cannot drift silently: with
            // every component <= 1 the triplet is FLOATS, so "1,1,1" is white. Reading it as bytes
            // would make it almost black -- a 255x error on the most innocuous-looking input.
            var got = Parse("1,1,1");
            Assert.Equal(1.0f, got.v, 4);
            Assert.Equal(0.0f, got.s, 4);
        }

        [Theory]
        [InlineData("")]
        [InlineData("#FFF")]        // 3-digit shorthand is NOT supported; better refused than guessed
        [InlineData("#GGGGGG")]
        [InlineData("1,2")]
        [InlineData("red")]
        public void AMalformedColourIsRefusedWithAReasonRatherThanGuessed(string raw)
        {
            HSVColor hsv;
            string why;
            Assert.False(VamMcpBridge.T_TryParseColor(raw, out hsv, out why));
            Assert.False(string.IsNullOrEmpty(why));
        }

        [Theory]
        [InlineData("#FF0000")]
        [InlineData("#00FF00")]
        [InlineData("#3A7BD5")]
        [InlineData("#808080")]
        [InlineData("#123456")]
        public void RgbSurvivesARoundTripThroughHsv(string hex)
        {
            // The conversion is used in BOTH directions -- parse on the way in, report rgb on the
            // way out -- so a one-way-only error would be invisible without this.
            HSVColor hsv;
            string why;
            Assert.True(VamMcpBridge.T_TryParseColor(hex, out hsv, out why));
            float r, g, b;
            VamMcpBridge.T_HsvToRgb(hsv.H, hsv.S, hsv.V, out r, out g, out b);
            string back = string.Format("#{0:X2}{1:X2}{2:X2}",
                (int)(r * 255f + 0.5f), (int)(g * 255f + 0.5f), (int)(b * 255f + 0.5f));
            Assert.Equal(hex.ToUpperInvariant(), back);
        }
    }

    public class UrlScopeTests
    {
        [Theory]
        // The install-root check, for a url param's relative path and a file-path action. It is
        // wider than the Saves/ write scope on purpose, since real textures live under these trees.
        [InlineData("Custom/Atom/Person/Textures/skin.png")]
        [InlineData("AddonPackages/Some.Pack.1.var")]
        [InlineData("Saves/scene/x.json")]
        public void PathsInsideTheInstallResolve(string rel)
        {
            using (var w = new VamWorld())
                Assert.NotNull(w.Bridge.T_ResolveUnderVamRoot(rel));
        }

        [Theory]
        [InlineData("../outside.png")]
        [InlineData("../../Windows/System32/config/SAM")]
        [InlineData("Custom/../../escape.png")]
        public void PathsOutsideTheInstallAreRefused(string rel)
        {
            using (var w = new VamWorld())
                Assert.Null(w.Bridge.T_ResolveUnderVamRoot(rel));
        }

        // ------------------------------------------------ a url param is never a WEB address
        // The install-root check alone would let one through. Mono's Path.GetFullPath keeps a
        // mid-path colon (seen live), so "<root>\zz:\x.png" looks inside the install, and VaM would
        // store the raw value. "https://..." has the same shape, so set_param could send a
        // WebBrowser or ImagePanel to the network. The tool for a web page is vam_core_browser,
        // which the user's client can gate by name. The test runtime keeps the colon too, so this
        // reproduces here.

        [Theory]
        [InlineData("https://example.invalid/x.png")]
        [InlineData("http://localhost:8760/")]
        [InlineData("file:///C:/Windows/win.ini")]
        [InlineData("zz:/x.png")]
        [InlineData("javascript:alert(1)")]
        [InlineData("data:text/html,hi")]
        [InlineData("HTTPS://EXAMPLE.INVALID/")]
        [InlineData("A.B.1:/../../outside.png")]
        [InlineData("../outside.png")]
        [InlineData("Custom/CON.png")]
        [InlineData("Saves/scene/nul.json")]
        [InlineData("Custom/com1.txt/x.vap")]
        [InlineData("Custom/CONIN$.png")]
        [InlineData("Custom/conout$")]
        [InlineData("Custom/CLOCK$.png")]
        public void AUrlParamRefusesWebAddressesOtherSchemesEscapesAndDevices(string want)
        {
            using (var w = new VamWorld())
                Assert.NotNull(w.Bridge.T_UrlScopeError(want));
        }

        [Theory]
        [InlineData("")]
        [InlineData("Custom/Images/x.png")]
        [InlineData("Creator.Pack.1:/Custom/Images/x.png")]
        [InlineData("Creator.Pack.latest:/Custom/Atom/Person/Textures/skin.png")]
        [InlineData("SELF:/Custom/Images/x.png")]
        public void AUrlParamTakesAFileOrAPackageAddress(string want)
        {
            using (var w = new VamWorld())
                Assert.Null(w.Bridge.T_UrlScopeError(want));
        }

        // VaM loads an image url from a local file OUTSIDE its folder (probed live). That is a read
        // the user asked for. A network share is refused: it makes Windows offer the user's
        // credentials to that server.
        [Theory]
        [InlineData("C:/Users/someone/Pictures/skin.png")]
        [InlineData(@"D:\Textures\skin.png")]
        public void AUrlParamTakesALocalFileOutsideTheInstall(string want)
        {
            using (var w = new VamWorld())
                Assert.Null(w.Bridge.T_UrlScopeError(want));
        }

        [Theory]
        [InlineData(@"\\server\share\skin.png")]
        [InlineData("//server/share/skin.png")]
        [InlineData("  \\\\server\\share\\skin.png")]
        public void AUrlParamRefusesANetworkShare(string want)
        {
            using (var w = new VamWorld())
                Assert.Contains("network share", w.Bridge.T_UrlScopeError(want));
        }

        [Fact]
        public void AFileActionRefusesALocalFileOutsideTheInstall()
        {
            // A file-path action may WRITE (a plugin's "save to file"), so it is kept in the
            // install.
            using (var w = new VamWorld())
                Assert.NotNull(w.Bridge.T_FileActionScopeError("C:/Users/someone/Pictures/x.vap"));
        }

        [Fact]
        public void AnAbsolutePathInsideTheInstallIsStillAFile()
        {
            using (var w = new VamWorld())
            {
                string abs = w.Bridge.T_ResolveUnderVamRoot("Custom/Images/x.png");
                Assert.Null(w.Bridge.T_UrlScopeError(abs));
            }
        }

        [Fact]
        public void TheInstallScopeIsWiderThanTheWriteScope()
        {
            // Both exist on purpose and answer different questions: what may be WRITTEN (Saves/ only)
            // versus what a relative path may REFERENCE (anything in the install).
            using (var w = new VamWorld())
            {
                Assert.NotNull(w.Bridge.T_ResolveUnderVamRoot("AddonPackages/x.var"));
                Assert.Null(w.Bridge.T_ResolveUnderSaves("AddonPackages/x.var"));
            }
        }
    }
}
