// SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
// The "real" library for tests/test_plugin_refs_tool.py (VaM's assemblies stand here). Each member
// is something a stand-in can get wrong without a compile error: an overload the app's call must
// still choose, a constant the app inlines, enum values, a struct whose PRIVATE reference field
// decides whether an iterator clears it, an indexer whose metadata name is not "Item".
[assembly: System.Reflection.AssemblyVersion("1.2.3.4")]
#pragma warning disable
namespace Lib
{
    public enum Mood { Calm = 1, Busy = 4 }

    public struct Slot
    {
        private string _label;
        public int Size;
    }

    public class Thing
    {
        public const int Limit = 7;
        public Thing() { }
        public static int Pick(int value) { return value; }
        public static int Pick(long value) { return 0; }
        public static int Pick(object value) { return 0; }
        [System.Runtime.CompilerServices.IndexerName("Chars")]
        public int this[int index] { get { return index; } }
        public virtual string Name { get { return null; } }
        public Mood Mood { get { return Mood.Calm; } }
        public Slot Slot { get { return default(Slot); } }
        private void Hidden() { }
    }
}
