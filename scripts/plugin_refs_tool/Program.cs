// SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
// What a built VamMcpBridge.dll REFERENCES, read with Mono.Cecil (metadata only: the DLL is
// never loaded or run). See PluginRefs.csproj for the commands and bepinex/refs/README.md for why.
//
// A DLL built against the stand-in reference assemblies (bepinex/refs) is only shippable if Mono,
// inside VaM, resolves every reference it makes to the SAME assembly, type and member the DLL built
// against VaM's real assemblies would. So "the same" is checked on the three tables Mono resolves
// from -- AssemblyRef (name, version, public key token, culture), TypeRef (scope + full name) and
// MemberRef (declaring type + name + signature, every type in it qualified by its assembly) -- and,
// beyond that, on the whole disassembly, so a different overload, constant or default argument
// baked into the IL is caught too.
using System;
using System.Collections.Generic;
using System.Globalization;
using System.IO;
using System.Linq;
using System.Security.Cryptography;
using System.Text;
using Mono.Cecil;
using Mono.Cecil.Cil;

static class Program
{
    static int Main(string[] args)
    {
        try
        {
            if (args.Length == 2 && args[0] == "manifest")
            {
                Console.Out.Write(Manifest.Text(args[1]));
                return 0;
            }
            if (args.Length == 3 && args[0] == "check") return Check(args[1], args[2]);
            if (args.Length == 3 && args[0] == "compare") return Compare(args[1], args[2]);
            if (args.Length == 2 && args[0] == "il")
            {
                Console.Out.Write(IlDump.Text(args[1]));
                return 0;
            }
            if (args.Length >= 4 && args[0] == "gen") return StubGen.Run(args.Skip(1).ToArray());
        }
        catch (Exception e) when (e is IOException || e is BadImageFormatException || e is UnauthorizedAccessException)
        {
            Console.Error.WriteLine("error: " + e.Message);
            return 2;
        }
        Console.Error.WriteLine(
            "usage: manifest <dll> | check <dll> <manifest> | compare <a.dll> <b.dll> | il <dll> |"
            + " gen <real.dll> <out dir> <reference dir>...");
        return 2;
    }

    /// <summary>The DLL's references against a committed manifest: equal, or exit 1 naming every
    /// line one has and the other does not.</summary>
    static int Check(string dll, string manifestPath)
    {
        var want = Manifest.Lines(File.ReadAllText(manifestPath));
        var got = Manifest.Lines(Manifest.Text(dll));
        int differ = Report("manifest", want, "dll", got);
        if (differ == 0)
        {
            Console.WriteLine("MATCH: " + Path.GetFileName(dll) + " makes exactly the references in "
                + Path.GetFileName(manifestPath) + " (" + Manifest.Summary(got) + ")");
            return 0;
        }
        Console.WriteLine("DIFFERENT: " + differ + " reference line(s) differ. A reference was added,"
            + " removed or changed: rebuild against VaM and re-record (python scripts/plugin_refs.py"
            + " record), which also regenerates the stand-in.");
        return 1;
    }

    static int Compare(string a, string b)
    {
        var ma = Manifest.Lines(Manifest.Text(a));
        var mb = Manifest.Lines(Manifest.Text(b));
        int refDiff = Report("A", ma, "B", mb);
        Console.WriteLine("references: " + (refDiff == 0 ? "EQUAL" : "DIFFERENT (" + refDiff + " line(s))")
            + "  A: " + Manifest.Summary(ma) + "  B: " + Manifest.Summary(mb));

        string[] ia = IlDump.Text(a).Split('\n');
        string[] ib = IlDump.Text(b).Split('\n');
        // Lines one dump has more often than the other (a multiset difference, so one inserted
        // line counts once instead of shifting everything after it), and the first place the two
        // part, with context.
        var count = new Dictionary<string, int>(StringComparer.Ordinal);
        foreach (string l in ia) count[l] = (count.TryGetValue(l, out int c) ? c : 0) + 1;
        foreach (string l in ib) count[l] = (count.TryGetValue(l, out int c) ? c : 0) - 1;
        int ilDiff = count.Values.Sum(v => Math.Abs(v));
        int first = 0;
        while (first < ia.Length && first < ib.Length && ia[first] == ib[first]) first++;
        if (ilDiff > 0 || ia.Length != ib.Length)
        {
            int from = Math.Max(0, first - 6);
            Console.WriteLine("  the dumps part at line " + (first + 1) + ". A:");
            for (int i = from; i < Math.Min(ia.Length, first + 10); i++) Console.WriteLine("    " + (i == first ? ">" : " ") + ia[i]);
            Console.WriteLine("  B:");
            for (int i = from; i < Math.Min(ib.Length, first + 10); i++) Console.WriteLine("    " + (i == first ? ">" : " ") + ib[i]);
            foreach (var kv in count.Where(kv => kv.Value != 0).Take(30))
                Console.WriteLine("  " + (kv.Value > 0 ? "only in A x" + kv.Value : "only in B x" + (-kv.Value)) + ": " + kv.Key);
        }
        Console.WriteLine("disassembly: " + (ilDiff == 0 && ia.Length == ib.Length ? "EQUAL" : "DIFFERENT (" + ilDiff + " line(s))")
            + " (" + ia.Length + " lines: every type, member, attribute and IL body)");

        string ha = Sha256(a), hb = Sha256(b);
        Console.WriteLine("bytes: " + (ha == hb ? "IDENTICAL" : "DIFFERENT") + "  A sha256=" + ha
            + "  B sha256=" + hb);
        return refDiff == 0 && ilDiff == 0 ? 0 : 1;
    }

    static int Report(string nameA, SortedSet<string> a, string nameB, SortedSet<string> b)
    {
        int n = 0;
        foreach (string line in a.Where(l => !b.Contains(l)))
        {
            Console.WriteLine("  only in " + nameA + ": " + line);
            n++;
        }
        foreach (string line in b.Where(l => !a.Contains(l)))
        {
            Console.WriteLine("  only in " + nameB + ": " + line);
            n++;
        }
        return n;
    }

    internal static string Sha256(string path)
    {
        using (var sha = SHA256.Create())
            return Convert.ToHexString(sha.ComputeHash(File.ReadAllBytes(path))).ToLowerInvariant();
    }

    /// <summary>A stable sort key for overloads: the signature, each type qualified by its assembly.</summary>
    internal static string SigKey(MethodReference m)
    {
        return Fmt.M(m);
    }

    internal static ModuleDefinition Read(string path)
    {
        // Immediate: every table is read up front, in a fixed order, so two equal DLLs print the
        // same text (Cecil learns "this TypeRef is a value type" from the signatures it reads).
        return ModuleDefinition.ReadModule(path, new ReaderParameters(ReadingMode.Immediate)
        {
            InMemory = true,
            ReadSymbols = false,
        });
    }
}

/// <summary>Type, method and field names with EVERY type qualified by the assembly it is
/// resolved from: the identity Mono uses, which Cecil's own FullName leaves out.</summary>
static class Fmt
{
    public static string Scope(TypeReference t)
    {
        while (t.DeclaringType != null) t = t.DeclaringType;
        IMetadataScope s = t.Scope;
        if (s is AssemblyNameReference a) return a.Name;
        if (s is ModuleDefinition) return "self";
        if (s is ModuleReference m) return "module:" + m.Name;
        return "?";
    }

    public static string Name(TypeReference t)
    {
        if (t.DeclaringType != null) return Name(t.DeclaringType) + "/" + t.Name;
        return string.IsNullOrEmpty(t.Namespace) ? t.Name : t.Namespace + "." + t.Name;
    }

    public static string T(TypeReference t)
    {
        if (t == null) return "<null>";
        switch (t)
        {
            case GenericParameter gp:
                return (gp.Type == GenericParameterType.Method ? "!!" : "!") + gp.Position;
            case ByReferenceType br:
                return T(br.ElementType) + "&";
            case PointerType pt:
                return T(pt.ElementType) + "*";
            case PinnedType pn:
                return T(pn.ElementType) + " pinned";
            case SentinelType st:
                return "... " + T(st.ElementType);
            case ArrayType at:
                return T(at.ElementType) + (at.IsVector ? "[]" : "[" + at.Rank + "d]");
            case GenericInstanceType gi:
                return T(gi.ElementType) + "<" + string.Join(",", gi.GenericArguments.Select(T)) + ">";
            case RequiredModifierType rq:
                return T(rq.ElementType) + " modreq(" + T(rq.ModifierType) + ")";
            case OptionalModifierType op:
                return T(op.ElementType) + " modopt(" + T(op.ModifierType) + ")";
            case FunctionPointerType fp:
                return "method " + T(fp.ReturnType) + " *(" + string.Join(",", fp.Parameters.Select(p => T(p.ParameterType))) + ")";
        }
        return (t.IsValueType ? "valuetype " : "") + "[" + Scope(t) + "]" + Name(t);
    }

    public static string M(MethodReference m)
    {
        if (m is GenericInstanceMethod gim)
            return M(gim.ElementMethod) + "<" + string.Join(",", gim.GenericArguments.Select(T)) + ">";
        var sb = new StringBuilder();
        if (m.HasThis) sb.Append("instance ");
        if (m.ExplicitThis) sb.Append("explicit ");
        if (m.CallingConvention != MethodCallingConvention.Default && m.CallingConvention != MethodCallingConvention.Generic)
            sb.Append(m.CallingConvention.ToString().ToLowerInvariant()).Append(' ');
        sb.Append(T(m.ReturnType)).Append(' ').Append(T(m.DeclaringType)).Append("::").Append(m.Name);
        if (m.HasGenericParameters) sb.Append('`').Append(m.GenericParameters.Count);
        sb.Append('(').Append(string.Join(",", m.Parameters.Select(p => T(p.ParameterType)))).Append(')');
        return sb.ToString();
    }

    public static string F(FieldReference f)
    {
        return T(f.FieldType) + " " + T(f.DeclaringType) + "::" + f.Name;
    }

    public static string Bytes(byte[] b)
    {
        return b == null ? "" : Convert.ToHexString(b).ToLowerInvariant();
    }

    public static string Const(object o)
    {
        if (o == null) return "null";
        if (o is string s) return Quote(s);
        if (o is float f) return "float32(" + BitConverter.SingleToInt32Bits(f).ToString("x8") + ")";
        if (o is double d) return "float64(" + BitConverter.DoubleToInt64Bits(d).ToString("x16") + ")";
        if (o is IFormattable fm) return o.GetType().Name + "(" + fm.ToString(null, CultureInfo.InvariantCulture) + ")";
        return o.GetType().Name + "(" + o + ")";
    }

    public static string Quote(string s)
    {
        var sb = new StringBuilder("\"");
        foreach (char c in s)
        {
            if (c == '"' || c == '\\') sb.Append('\\').Append(c);
            else if (c < 0x20 || c > 0x7e) sb.Append("\\u").Append(((int)c).ToString("x4"));
            else sb.Append(c);
        }
        return sb.Append('"').ToString();
    }
}

/// <summary>The three tables Mono resolves a plugin's references from, as sorted lines.</summary>
static class Manifest
{
    public const string Header =
        "# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0\n"
        + "# Every assembly, type and member VamMcpBridge.dll references, as recorded from the build\n"
        + "# against VaM's REAL assemblies (python scripts/plugin_refs.py record). A DLL built against the\n"
        + "# stand-in in bepinex/refs must make exactly these references (python scripts/plugin_refs.py\n"
        + "# check). Generated: do not edit. Names and signatures only: no VaM, Unity or BepInEx code.\n";

    public static string Text(string dll)
    {
        ModuleDefinition module = Program.Read(dll);
        var lines = new SortedSet<string>(StringComparer.Ordinal);
        foreach (AssemblyNameReference a in module.AssemblyReferences)
        {
            string token = a.PublicKeyToken == null || a.PublicKeyToken.Length == 0 ? "null" : Fmt.Bytes(a.PublicKeyToken);
            lines.Add("assemblyref " + a.Name + " version=" + a.Version + " token=" + token
                + " culture=" + (string.IsNullOrEmpty(a.Culture) ? "neutral" : a.Culture)
                + " flags=0x" + ((uint)a.Attributes).ToString("x") + " hash=" + (Fmt.Bytes(a.Hash) == "" ? "none" : Fmt.Bytes(a.Hash)));
        }
        foreach (TypeReference t in module.GetTypeReferences())
            lines.Add("typeref [" + Fmt.Scope(t) + "]" + Fmt.Name(t));
        foreach (MemberReference m in module.GetMemberReferences())
        {
            if (m is MethodReference mr) lines.Add("memberref method " + Fmt.M(mr));
            else if (m is FieldReference fr) lines.Add("memberref field " + Fmt.F(fr));
            else lines.Add("memberref ? " + m.FullName);
        }
        return Header + string.Join("\n", lines) + "\n";
    }

    public static SortedSet<string> Lines(string text)
    {
        var set = new SortedSet<string>(StringComparer.Ordinal);
        foreach (string raw in text.Replace("\r\n", "\n").Split('\n'))
        {
            string line = raw.TrimEnd();
            if (line.Length == 0 || line.StartsWith("#", StringComparison.Ordinal)) continue;
            set.Add(line);
        }
        return set;
    }

    public static string Summary(SortedSet<string> lines)
    {
        int a = lines.Count(l => l.StartsWith("assemblyref ", StringComparison.Ordinal));
        int t = lines.Count(l => l.StartsWith("typeref ", StringComparison.Ordinal));
        int m = lines.Count(l => l.StartsWith("memberref ", StringComparison.Ordinal));
        return a + " assembly, " + t + " type, " + m + " member refs";
    }
}

/// <summary>A normalised disassembly: every type, field, method (with its IL), property, event and
/// attribute, with tokens printed as the names they resolve to. Two builds of the same source that
/// reference the same things print the same text.</summary>
static class IlDump
{
    public static string Text(string dll)
    {
        ModuleDefinition module = Program.Read(dll);
        var o = new StringBuilder();
        AssemblyDefinition asm = module.Assembly;
        if (asm != null)
        {
            AssemblyNameDefinition n = asm.Name;
            o.Append("assembly ").Append(n.Name).Append(" version=").Append(n.Version)
                .Append(" flags=0x").Append(((uint)n.Attributes).ToString("x"))
                .Append(" hashalg=").Append(n.HashAlgorithm)
                .Append(" publickey=").Append(Fmt.Bytes(n.PublicKey)).Append('\n');
            Attrs(o, "  ", asm);
        }
        o.Append("module ").Append(module.Name).Append(" kind=").Append(module.Kind)
            .Append(" runtime=").Append(module.RuntimeVersion).Append(" arch=").Append(module.Architecture)
            .Append(" attrs=").Append(module.Attributes).Append(" chars=").Append(module.Characteristics).Append('\n');
        Attrs(o, "  ", module);
        foreach (ModuleReference mr in module.ModuleReferences) o.Append("  moduleref ").Append(mr.Name).Append('\n');
        foreach (Resource r in module.Resources)
        {
            o.Append("  resource ").Append(r.Name).Append(' ').Append(r.ResourceType);
            if (r is EmbeddedResource er) o.Append(" sha256=").Append(Convert.ToHexString(SHA256.HashData(er.GetResourceData())));
            o.Append('\n');
        }
        foreach (TypeDefinition t in module.GetTypes()) Type(o, t);
        return o.ToString();
    }

    static void Type(StringBuilder o, TypeDefinition t)
    {
        o.Append("type 0x").Append(((uint)t.Attributes).ToString("x")).Append(' ').Append(Fmt.Name(t));
        if (t.BaseType != null) o.Append(" extends ").Append(Fmt.T(t.BaseType));
        o.Append('\n');
        if (t.HasLayoutInfo) o.Append("  layout pack=").Append(t.PackingSize).Append(" size=").Append(t.ClassSize).Append('\n');
        GenericParams(o, "  ", t);
        foreach (InterfaceImplementation i in t.Interfaces)
        {
            o.Append("  implements ").Append(Fmt.T(i.InterfaceType)).Append('\n');
            Attrs(o, "    ", i);
        }
        Attrs(o, "  ", t);
        foreach (FieldDefinition f in t.Fields)
        {
            o.Append("  field 0x").Append(((uint)f.Attributes).ToString("x")).Append(' ').Append(Fmt.T(f.FieldType))
                .Append(' ').Append(f.Name);
            if (f.HasConstant) o.Append(" = ").Append(Fmt.Const(f.Constant));
            if (f.InitialValue != null && f.InitialValue.Length > 0) o.Append(" data=").Append(Fmt.Bytes(f.InitialValue));
            if (f.Offset >= 0) o.Append(" offset=").Append(f.Offset);
            o.Append('\n');
            Attrs(o, "    ", f);
        }
        foreach (MethodDefinition m in t.Methods) Method(o, m);
        foreach (PropertyDefinition p in t.Properties)
        {
            o.Append("  property 0x").Append(((uint)p.Attributes).ToString("x")).Append(' ').Append(Fmt.T(p.PropertyType))
                .Append(' ').Append(p.Name).Append('(').Append(string.Join(",", p.Parameters.Select(x => Fmt.T(x.ParameterType)))).Append(')')
                .Append(" get=").Append(p.GetMethod == null ? "-" : p.GetMethod.Name)
                .Append(" set=").Append(p.SetMethod == null ? "-" : p.SetMethod.Name).Append('\n');
            Attrs(o, "    ", p);
        }
        foreach (EventDefinition e in t.Events)
        {
            o.Append("  event 0x").Append(((uint)e.Attributes).ToString("x")).Append(' ').Append(Fmt.T(e.EventType))
                .Append(' ').Append(e.Name).Append(" add=").Append(e.AddMethod == null ? "-" : e.AddMethod.Name)
                .Append(" remove=").Append(e.RemoveMethod == null ? "-" : e.RemoveMethod.Name).Append('\n');
            Attrs(o, "    ", e);
        }
    }

    static void Method(StringBuilder o, MethodDefinition m)
    {
        o.Append("  method 0x").Append(((uint)m.Attributes).ToString("x")).Append(" impl=0x")
            .Append(((uint)m.ImplAttributes).ToString("x")).Append(' ').Append(Fmt.M(m)).Append('\n');
        GenericParams(o, "    ", m);
        Attrs(o, "    ", m);
        if (m.MethodReturnType.HasCustomAttributes) Attrs(o, "    return ", m.MethodReturnType);
        foreach (ParameterDefinition p in m.Parameters)
        {
            o.Append("    param ").Append(p.Index).Append(" 0x").Append(((uint)p.Attributes).ToString("x"))
                .Append(' ').Append(p.Name);
            if (p.HasConstant) o.Append(" = ").Append(Fmt.Const(p.Constant));
            o.Append('\n');
            Attrs(o, "      ", p);
        }
        foreach (MethodReference ov in m.Overrides) o.Append("    overrides ").Append(Fmt.M(ov)).Append('\n');
        if (m.HasPInvokeInfo) o.Append("    pinvoke ").Append(m.PInvokeInfo.Module.Name).Append(' ').Append(m.PInvokeInfo.EntryPoint).Append('\n');
        if (!m.HasBody) return;
        MethodBody body = m.Body;
        o.Append("    body maxstack=").Append(body.MaxStackSize).Append(" initlocals=").Append(body.InitLocals).Append('\n');
        foreach (VariableDefinition v in body.Variables)
            o.Append("    local ").Append(v.Index).Append(' ').Append(Fmt.T(v.VariableType)).Append('\n');
        foreach (Instruction i in body.Instructions)
            o.Append("    IL_").Append(i.Offset.ToString("x4")).Append(": ").Append(i.OpCode.Name)
                .Append(Operand(i.Operand)).Append('\n');
        foreach (ExceptionHandler h in body.ExceptionHandlers)
            o.Append("    handler ").Append(h.HandlerType)
                .Append(" try=").Append(Label(h.TryStart)).Append('-').Append(Label(h.TryEnd))
                .Append(" handler=").Append(Label(h.HandlerStart)).Append('-').Append(Label(h.HandlerEnd))
                .Append(" filter=").Append(Label(h.FilterStart))
                .Append(" catch=").Append(h.CatchType == null ? "-" : Fmt.T(h.CatchType)).Append('\n');
    }

    static string Label(Instruction i)
    {
        return i == null ? "-" : "IL_" + i.Offset.ToString("x4");
    }

    static string Operand(object x)
    {
        switch (x)
        {
            case null: return "";
            case TypeReference t: return " " + Fmt.T(t);
            case MethodReference m: return " " + Fmt.M(m);
            case FieldReference f: return " " + Fmt.F(f);
            case Instruction i: return " " + Label(i);
            case Instruction[] arr: return " (" + string.Join(",", arr.Select(Label)) + ")";
            case string s: return " " + Fmt.Quote(s);
            case VariableDefinition v: return " V_" + v.Index;
            case ParameterDefinition p: return " P_" + p.Index;
            case CallSite c: return " callsite " + Fmt.T(c.ReturnType) + "(" + string.Join(",", c.Parameters.Select(p => Fmt.T(p.ParameterType))) + ")";
        }
        return " " + Fmt.Const(x);
    }

    static void GenericParams(StringBuilder o, string indent, IGenericParameterProvider p)
    {
        if (!p.HasGenericParameters) return;
        foreach (GenericParameter g in p.GenericParameters)
        {
            o.Append(indent).Append("generic ").Append(g.Position).Append(' ').Append(g.Name).Append(" 0x")
                .Append(((uint)g.Attributes).ToString("x"));
            foreach (GenericParameterConstraint c in g.Constraints) o.Append(" : ").Append(Fmt.T(c.ConstraintType));
            o.Append('\n');
        }
    }

    static void Attrs(StringBuilder o, string indent, ICustomAttributeProvider p)
    {
        if (!p.HasCustomAttributes) return;
        foreach (CustomAttribute a in p.CustomAttributes)
            o.Append(indent).Append("attr ").Append(Fmt.M(a.Constructor)).Append(" blob=").Append(Fmt.Bytes(a.GetBlob())).Append('\n');
    }
}
