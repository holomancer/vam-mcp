// P4-27 item 3: the bridge now runs its OWN fail-closed audio-output-state check (UiOps.cs,
// UiAudioStateMatch), so a bridge-direct caller (scripts/ui_live.py is one, in this repo) gets the
// same protection as one that goes through the hub's `_UI_AUDIO_STATE_LABEL_PATTERNS`
// (src/vam_mcp/core_tools.py). Two independent word lists enforcing the same rule are exactly how
// D-029 quietly stops meaning the same thing on both sides of the wire, so THIS PINS THEM TOGETHER
// by reading the Python source directly -- pinning the C# list against itself would prove nothing,
// the same reasoning tests/test_wire_categories.py already uses to pin error categories the other
// direction.
using System.Collections.Generic;
using System.IO;
using System.Linq;
using System.Runtime.CompilerServices;
using System.Text.RegularExpressions;
using Xunit;

namespace VamMcp.Tests
{
    public class UiAudioLabelPatternPinTests
    {
        /// <summary>The repo root, derived from THIS FILE's own compile-time path
        /// (tests/csharp/UiAudioLabelPatternPinTests.cs) rather than a marker file or the test
        /// runner's working directory, which varies with how `dotnet test` is invoked.</summary>
        static string RepoRoot([CallerFilePath] string here = "")
        {
            return Path.GetFullPath(Path.Combine(Path.GetDirectoryName(here), "..", ".."));
        }

        static HashSet<string> PythonPatterns()
        {
            string path = Path.Combine(RepoRoot(), "src", "vam_mcp", "core_tools.py");
            string text = File.ReadAllText(path);
            Match m = Regex.Match(
                text,
                @"_UI_AUDIO_STATE_LABEL_PATTERNS:\s*tuple\[str,\s*\.\.\.\]\s*=\s*\(([^)]*)\)",
                RegexOptions.Singleline);
            Assert.True(m.Success,
                "could not find _UI_AUDIO_STATE_LABEL_PATTERNS in core_tools.py -- the pin's own "
                + "extractor is broken, not necessarily the list itself");

            var patterns = new HashSet<string>();
            foreach (Match lit in Regex.Matches(m.Groups[1].Value, "\"([^\"]*)\""))
                patterns.Add(lit.Groups[1].Value);
            Assert.True(patterns.Count > 0,
                "extracted zero patterns from core_tools.py's tuple literal -- the regex matched "
                + "the assignment but not its contents, which would silently pass as an empty set");
            return patterns;
        }

        [Fact]
        public void TheBridgeSAudioPatternListMatchesThePythonHubSListExactly()
        {
            HashSet<string> python = PythonPatterns();
            var bridge = new HashSet<string>(VamMcpBridge.T_UiAudioStateLabelPatterns());

            Assert.True(python.SetEquals(bridge),
                "the bridge's and the hub's audio-output-state pattern lists have drifted apart -- "
                + "bridge-only: [" + string.Join(", ", bridge.Except(python).ToArray())
                + "], hub-only: [" + string.Join(", ", python.Except(bridge).ToArray()) + "]. Edit "
                + "BOTH UiOps.cs's UiAudioStateLabelPatterns and core_tools.py's "
                + "_UI_AUDIO_STATE_LABEL_PATTERNS together, never one alone.");
        }

        // Refusal audit phase 4 (#49): matched by WORD, as the hub's _ui_audio_state_match does --
        // over ONE shared label list, which the hub's suite reads too, so the two cannot disagree.
        public static IEnumerable<object[]> SharedLabels()
        {
            string path = Path.Combine(RepoRoot(), "tests", "fixtures", "ui_audio_labels.json");
            using (var doc = System.Text.Json.JsonDocument.Parse(File.ReadAllText(path)))
            {
                var rows = new List<object[]>();
                foreach (var p in doc.RootElement.GetProperty("labels").EnumerateObject())
                    rows.Add(new object[] {
                        p.Name,
                        p.Value.ValueKind == System.Text.Json.JsonValueKind.Null ? null : p.Value.GetString()
                    });
                Assert.True(rows.Count >= 30, "the shared label list is missing or truncated");
                foreach (var r in rows) yield return r;
            }
        }

        [Theory]
        [MemberData(nameof(SharedLabels))]
        public void TheBridgeClassifiesTheSharedLabelsAsTheHubDoes(string label, string expected)
        {
            Assert.Equal(expected, VamMcpBridge.T_UiAudioStateMatch(label));
        }

        static HashSet<string> PythonBodyWords()
        {
            string text = File.ReadAllText(Path.Combine(RepoRoot(), "src", "vam_mcp", "audio.py"));
            Match m = Regex.Match(text, @"_BODY_WORDS:\s*frozenset\[str\]\s*=\s*frozenset\(\s*\{([^}]*)\}",
                RegexOptions.Singleline);
            Assert.True(m.Success, "could not find _BODY_WORDS in audio.py");
            var words = new HashSet<string>();
            foreach (Match lit in Regex.Matches(m.Groups[1].Value, "\"([^\"]*)\""))
                words.Add(lit.Groups[1].Value);
            Assert.True(words.Count >= 8, "extracted too few body words -- the extractor is broken");
            return words;
        }

        [Fact]
        public void TheBridgesBodyWordsMatchTheHubsExactly()
        {
            HashSet<string> python = PythonBodyWords();
            var bridge = new HashSet<string>(VamMcpBridge.T_UiAudioBodyWords());
            Assert.True(python.SetEquals(bridge),
                "body words drifted: bridge-only [" + string.Join(", ", bridge.Except(python).ToArray())
                + "], hub-only [" + string.Join(", ", python.Except(bridge).ToArray()) + "]");
        }

        [Fact]
        public void TheExtractorReadsARealNonEmptyListSoATrivialRegexCannotFakeAPass()
        {
            // Guards the pin ITSELF: a regex that matched nothing (or matched some unrelated empty
            // tuple) would make the equality test above vacuously true against an empty bridge list
            // too, if UiAudioStateLabelPatterns were ever emptied by mistake.
            Assert.True(PythonPatterns().Count >= 7,
                "expected at least the 7 documented patterns (mute/volume/speaker/audio device/"
                + "audio output/output device/sound device); found fewer -- either the source list "
                + "shrank or the extractor is not reading the real tuple");
        }
    }
}
