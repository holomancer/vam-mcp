// SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
// The "plugin" for tests/test_plugin_refs_tool.py: built once against lib.cs (the real library)
// and once against the stand-in the tool generates from that build.
#pragma warning disable
using System.Collections.Generic;
using Lib;

namespace App
{
    public class MyThing : Thing
    {
        public override string Name { get { return "mine"; } }
    }

    public static class Uses
    {
        public static int Calls(Thing t, string s)
        {
            short small = 3;
            int a = Thing.Pick(small) + Thing.Pick(Thing.Limit) + t[2] + s[0] + s.Length;
            if (t.Mood == Mood.Busy) a += 1;
            return a + Thing.Pick(s).GetHashCode();
        }

        public static IEnumerable<int> Sizes(Thing t)
        {
            Slot held = t.Slot;
            yield return held.Size;
            yield return held.Size + (int)Mood.Calm;
        }
    }
}
