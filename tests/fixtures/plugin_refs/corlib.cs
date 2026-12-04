// SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
// A tiny base class library for tests/test_plugin_refs_tool.py, compiled as "mscorlib" with
// -nostdlib+. It declares what the C# compiler needs plus what lib.cs and app.cs use. Like Mono's
// mscorlib, IEnumerator<T> lists IEnumerator BEFORE IDisposable (Roslyn copies that order into an
// iterator's InterfaceImpl rows, so a stand-in must keep it).
#pragma warning disable
namespace System
{
    public class Object
    {
        public Object() { }
        public virtual bool Equals(object obj) { return false; }
        public virtual int GetHashCode() { return 0; }
        public virtual string ToString() { return null; }
        public static bool ReferenceEquals(object a, object b) { return false; }
    }
    public abstract class ValueType { protected ValueType() { } }
    public abstract class Enum : ValueType { protected Enum() { } }
    public struct Void { }
    public struct Boolean { }
    public struct Char { }
    public struct SByte { }
    public struct Byte { }
    public struct Int16 { }
    public struct UInt16 { }
    public struct Int32 { }
    public struct UInt32 { }
    public struct Int64 { }
    public struct UInt64 { }
    public struct Single { }
    public struct Double { }
    public struct IntPtr { }
    public struct UIntPtr { }
    public struct RuntimeTypeHandle { }
    public struct RuntimeFieldHandle { }
    public struct RuntimeMethodHandle { }
    public struct Nullable<T> where T : struct { }
    public sealed class String
    {
        [System.Runtime.CompilerServices.IndexerName("Chars")]
        public char this[int index] { get { return default(char); } }
        public int Length { get { return 0; } }
        public static string Concat(string a, string b) { return null; }
        public static string Concat(object a, object b) { return null; }
    }
    public abstract class Array { public int Length { get { return 0; } } }
    public abstract class Delegate { }
    public abstract class MulticastDelegate : Delegate { }
    public abstract class Attribute { protected Attribute() { } }
    public sealed class DBNull { }
    public class Exception { public Exception() { } public Exception(string message) { } }
    public class NotSupportedException : Exception { public NotSupportedException() { } }
    public interface IDisposable { void Dispose(); }
    public enum AttributeTargets { All = 32767 }
    public sealed class AttributeUsageAttribute : Attribute
    {
        public AttributeUsageAttribute(AttributeTargets validOn) { }
        public bool AllowMultiple { get { return false; } set { } }
        public bool Inherited { get { return false; } set { } }
    }
    public sealed class ParamArrayAttribute : Attribute { public ParamArrayAttribute() { } }
}
namespace System.Collections
{
    public interface IEnumerable { IEnumerator GetEnumerator(); }
    public interface IEnumerator { bool MoveNext(); object Current { get; } void Reset(); }
}
namespace System.Collections.Generic
{
    public interface IEnumerable<T> : System.Collections.IEnumerable { new IEnumerator<T> GetEnumerator(); }
    public interface IEnumerator<T> : System.Collections.IEnumerator, System.IDisposable { new T Current { get; } }
}
namespace System.Reflection
{
    public sealed class DefaultMemberAttribute : Attribute { public DefaultMemberAttribute(string memberName) { } }
    public sealed class AssemblyVersionAttribute : Attribute { public AssemblyVersionAttribute(string version) { } }
}
namespace System.Runtime.CompilerServices
{
    public static class IsVolatile { }
    public sealed class IndexerNameAttribute : Attribute { public IndexerNameAttribute(string indexerName) { } }
}
namespace System.Runtime.InteropServices
{
    public sealed class OptionalAttribute : Attribute { public OptionalAttribute() { } }
}
namespace System.Threading
{
    public sealed class Thread
    {
        public static Thread CurrentThread { get { return null; } }
        public int ManagedThreadId { get { return 0; } }
    }
}
