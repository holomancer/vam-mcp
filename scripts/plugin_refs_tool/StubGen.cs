// SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
// Write the stand-in reference sources (bepinex/refs/src/<Assembly>.cs) from what a DLL built
// against VaM's REAL assemblies references. LOCAL ONLY: it reads VaM's, Unity's and BepInEx's
// assemblies with Cecil (metadata only, never loaded) and writes DECLARATIONS ONLY -- names,
// signatures, constants -- every body `throw null` or empty. No VaM, Unity or BepInEx code is copied.
//
// What it declares, per assembly the plugin references (the base class library too, from VaM's own
// Mono mscorlib/System/System.Core, so even interface order matches):
//   - every type the plugin names and every type these declarations mention, each with its nesting
//     parents and its whole base chain;
//   - every member the plugin names (a MemberRef or a named attribute argument), on the type that
//     DECLARES it, and beside a method every other visible overload of its name, so a call has the
//     same overloads to choose from as against the real type (except overloads that use a pointer,
//     which the plugin cannot call; a constructor or an indexer brings no overloads with it);
//   - the other half of a paired operator (== and !=), which C# requires;
//   - every visible constant of a declared type (the plugin inlines constants, so they make no
//     MemberRef) and every value of a declared enum;
//   - every visible instance field of a declared struct, and one placeholder for each of its other
//     instance fields (none in the primitive types);
//   - the virtual a plugin type or a declared member overrides;
//   - those of a declared type's public interfaces that are declared too, implemented explicitly;
//   - every member of an interface that a plugin type implements or a declared type lists;
//   - the core types and members the compiler needs whether or not the plugin names them;
//   - one extra constructor in each non-static class, for the stand-ins derived from it to chain to.
// Visibility, static/virtual/override, struct/class/interface/enum/delegate, generic parameters and
// constraints, ref/out/params, optional defaults and the assembly version are copied, because each
// one changes the IL or the signature the compiler emits against it.
using System;
using System.Collections.Generic;
using System.Globalization;
using System.IO;
using System.Linq;
using System.Text;
using Mono.Cecil;

static class StubGen
{
    sealed class DirResolver : IAssemblyResolver
    {
        readonly List<string> _dirs;
        readonly Dictionary<string, AssemblyDefinition> _cache = new Dictionary<string, AssemblyDefinition>(StringComparer.OrdinalIgnoreCase);

        public DirResolver(IEnumerable<string> dirs) { _dirs = dirs.ToList(); }

        public AssemblyDefinition Resolve(AssemblyNameReference name)
        {
            return Resolve(name, null);
        }

        public AssemblyDefinition Resolve(AssemblyNameReference name, ReaderParameters parameters)
        {
            AssemblyDefinition found;
            if (_cache.TryGetValue(name.Name, out found)) return found;
            foreach (string dir in _dirs)
            {
                string path = Path.Combine(dir, name.Name + ".dll");
                if (!File.Exists(path)) continue;
                found = AssemblyDefinition.ReadAssembly(path, new ReaderParameters(ReadingMode.Deferred)
                {
                    AssemblyResolver = this,
                    InMemory = true,
                    ReadSymbols = false,
                });
                _cache[name.Name] = found;
                return found;
            }
            throw new AssemblyResolutionException(name);
        }

        public void Dispose() { }
    }

    sealed class Need
    {
        public TypeDefinition Def;
        public readonly HashSet<IMemberDefinition> Members = new HashSet<IMemberDefinition>();
        public bool AllMembers;
    }

    static readonly Dictionary<TypeDefinition, Need> _need = new Dictionary<TypeDefinition, Need>();
    static bool _changed;
    static readonly List<string> _warnings = new List<string>();

    //: The core types the C# compiler needs from a corlib whether or not the plugin names them
    //: (keywords, `params`, `[Optional]`, indexers, enums, delegates, `throw`), and the type of the
    //: marker constructor every non-static stand-in class gets.
    static readonly string[] CorlibCore =
    {
        "System.Object", "System.ValueType", "System.Enum", "System.Void", "System.Boolean", "System.Char",
        "System.SByte", "System.Byte", "System.Int16", "System.UInt16", "System.Int32", "System.UInt32",
        "System.Int64", "System.UInt64", "System.Single", "System.Double", "System.String", "System.IntPtr",
        "System.UIntPtr", "System.Array", "System.Delegate", "System.MulticastDelegate", "System.Attribute",
        "System.AttributeUsageAttribute", "System.AttributeTargets", "System.ParamArrayAttribute",
        "System.Runtime.InteropServices.OptionalAttribute", "System.Reflection.DefaultMemberAttribute",
        "System.Runtime.CompilerServices.IsVolatile", "System.RuntimeTypeHandle", "System.RuntimeFieldHandle",
        "System.RuntimeMethodHandle", "System.Exception", "System.DBNull", "System.IDisposable",
        "System.Collections.IEnumerable", "System.Collections.IEnumerator",
        "System.Collections.Generic.IEnumerable`1", "System.Collections.Generic.IEnumerator`1",
        "System.Nullable`1", "System.Reflection.AssemblyVersionAttribute",
        "System.Runtime.CompilerServices.IndexerNameAttribute",
    };

    public static int Run(string[] args)
    {
        if (args.Length < 3)
        {
            Console.Error.WriteLine("usage: gen <real.dll> <out dir> <reference dir>...");
            return 2;
        }
        string realDll = args[0], outDir = args[1];
        var dirs = args.Skip(2).ToList();

        var resolver = new DirResolver(dirs);
        ModuleDefinition plugin = ModuleDefinition.ReadModule(realDll, new ReaderParameters(ReadingMode.Immediate)
        {
            AssemblyResolver = resolver,
            InMemory = true,
            ReadSymbols = false,
        });
        _self = plugin.Assembly.Name.Name;

        ModuleDefinition corlib = resolver.Resolve((AssemblyNameReference)plugin.TypeSystem.CoreLibrary).MainModule;
        foreach (string name in CorlibCore)
        {
            TypeDefinition t = corlib.GetType(name);
            if (t == null) throw new InvalidOperationException("the corlib has no " + name);
            Add(t);
        }
        TypeDefinition usage = corlib.GetType("System.AttributeUsageAttribute");
        foreach (MethodDefinition m in usage.Methods) if (m.IsPublic && !m.IsStatic) AddMember(m, false);
        foreach (string attr in new[] { "System.ParamArrayAttribute", "System.Runtime.InteropServices.OptionalAttribute", "System.Reflection.DefaultMemberAttribute", "System.Reflection.AssemblyVersionAttribute", "System.Runtime.CompilerServices.IndexerNameAttribute" })
            foreach (MethodDefinition m in corlib.GetType(attr).Methods) if (m.IsConstructor && m.IsPublic) AddMember(m, false);
        // Members the compiler turns into IL of its own, so the real DLL has no reference to them,
        // but the source still names them: `array.Length` is `ldlen`, ReferenceEquals is `ceq`.
        TypeDefinition array = corlib.GetType("System.Array");
        AddProperty(array.Properties.First(p => p.Name == "Length"));
        foreach (MethodDefinition m in corlib.GetType("System.Object").Methods)
            if (m.Name == "ReferenceEquals") AddMember(m, false);

        Seed(plugin);
        int rounds = 0;
        do
        {
            _changed = false;
            foreach (Need n in _need.Values.ToList()) Close(n);
            rounds++;
        } while (_changed && rounds < 50);

        Directory.CreateDirectory(outDir);
        foreach (string old in Directory.GetFiles(outDir, "*.cs")) File.Delete(old);
        var byAsm = _need.Values.GroupBy(n => AsmOf(n.Def)).OrderBy(g => g.Key, StringComparer.Ordinal);
        int types = 0, members = 0;
        foreach (var group in byAsm)
        {
            var w = new Writer(group.Key);
            string text = w.Write(group.Select(n => n).ToList());
            File.WriteAllText(Path.Combine(outDir, group.Key + ".cs"), text);
            types += group.Count();
            members += group.Sum(n => n.Members.Count);
            Console.WriteLine("wrote " + group.Key + ".cs: " + group.Count() + " types, needs "
                + (w.Deps.Count == 0 ? "-" : string.Join(", ", w.Deps.OrderBy(d => d, StringComparer.Ordinal))));
        }
        foreach (string warning in _warnings.Distinct()) Console.WriteLine("warning: " + warning);
        Console.WriteLine("--- " + types + " types, " + members + " members, closure in " + rounds + " rounds ---");
        return 0;
    }

    // ----- what to declare -----

    internal static string AsmOf(TypeDefinition t)
    {
        return t.Module.Assembly.Name.Name;
    }

    //: The plugin's own assembly: its types are compiled from bepinex/*.cs, never declared here.
    static string _self;

    internal static bool IsSelf(TypeDefinition t)
    {
        return AsmOf(t) == _self;
    }

    static TypeDefinition SafeResolve(TypeReference r)
    {
        try { return r.Resolve(); }
        catch (AssemblyResolutionException) { return null; }
    }

    static void Seed(ModuleDefinition plugin)
    {
        foreach (TypeReference t in plugin.GetTypeReferences()) AddRef(t);
        foreach (MemberReference m in plugin.GetMemberReferences())
        {
            AddRef(m.DeclaringType);
            IMemberDefinition def = m.Resolve();
            if (def == null) throw new InvalidOperationException("cannot resolve " + m.FullName);
            AddMember(def, true);
        }
        foreach (TypeDefinition t in plugin.GetTypes())
        {
            foreach (InterfaceImplementation i in t.Interfaces)
            {
                TypeDefinition id = SafeResolve(i.InterfaceType);
                if (id != null && !IsSelf(id)) Add(id).AllMembers = true;
            }
            // A plugin method that OVERRIDES a stand-in virtual needs that virtual declared.
            foreach (MethodDefinition m in t.Methods)
                if (m.IsVirtual && !m.IsNewSlot)
                {
                    MethodDefinition b = FindOverridden(t, m);
                    if (b != null && !IsSelf(b.DeclaringType)) AddMember(b, false);
                }
            foreach (CustomAttribute a in AllAttributes(t)) AddNamedArgs(a);
        }
    }

    static IEnumerable<CustomAttribute> AllAttributes(TypeDefinition t)
    {
        foreach (CustomAttribute a in t.CustomAttributes) yield return a;
        foreach (MethodDefinition m in t.Methods) foreach (CustomAttribute a in m.CustomAttributes) yield return a;
        foreach (FieldDefinition f in t.Fields) foreach (CustomAttribute a in f.CustomAttributes) yield return a;
        foreach (PropertyDefinition p in t.Properties) foreach (CustomAttribute a in p.CustomAttributes) yield return a;
        if (t.Module.Assembly != null && t.DeclaringType == null && t.Name == "<Module>")
            foreach (CustomAttribute a in t.Module.Assembly.CustomAttributes) yield return a;
    }

    static void AddNamedArgs(CustomAttribute a)
    {
        TypeDefinition at = SafeResolve(a.AttributeType);
        if (at == null || IsSelf(at)) return;
        foreach (CustomAttributeNamedArgument p in a.Properties)
        {
            PropertyDefinition pd = FindUp(at, x => x.Properties.FirstOrDefault(q => q.Name == p.Name));
            if (pd != null) AddProperty(pd);
        }
        foreach (CustomAttributeNamedArgument f in a.Fields)
        {
            FieldDefinition fd = FindUp(at, x => x.Fields.FirstOrDefault(q => q.Name == f.Name));
            if (fd != null) AddMember(fd, false);
        }
    }

    static T FindUp<T>(TypeDefinition t, Func<TypeDefinition, T> pick) where T : class
    {
        for (TypeDefinition c = t; c != null; c = c.BaseType == null ? null : SafeResolve(c.BaseType))
        {
            T found = pick(c);
            if (found != null) return found;
        }
        return null;
    }

    internal static MethodDefinition FindOverridden(TypeDefinition t, MethodDefinition m)
    {
        for (TypeReference b = t.BaseType; b != null;)
        {
            TypeDefinition bd = SafeResolve(b);
            if (bd == null) return null;
            foreach (MethodDefinition c in bd.Methods)
                if (c.Name == m.Name && c.IsVirtual && SameParams(c, m))
                    return c.IsNewSlot || FindOverridden(bd, c) == null ? c : FindOverridden(bd, c);
            b = bd.BaseType;
        }
        return null;
    }

    static bool SameParams(MethodDefinition a, MethodDefinition b)
    {
        if (a.Parameters.Count != b.Parameters.Count) return false;
        if (a.GenericParameters.Count != b.GenericParameters.Count) return false;
        for (int i = 0; i < a.Parameters.Count; i++)
            if (a.Parameters[i].ParameterType.FullName != b.Parameters[i].ParameterType.FullName) return false;
        return true;
    }

    static Need Add(TypeDefinition d)
    {
        Need n;
        if (_need.TryGetValue(d, out n)) return n;
        n = new Need { Def = d };
        _need[d] = n;
        _changed = true;
        return n;
    }

    /// <summary>Every stand-in type a type reference mentions (element types, generic arguments).</summary>
    internal static void AddRef(TypeReference r)
    {
        if (r == null) return;
        switch (r)
        {
            case GenericParameter _:
                return;
            case GenericInstanceType gi:
                AddRef(gi.ElementType);
                foreach (TypeReference a in gi.GenericArguments) AddRef(a);
                return;
            case TypeSpecification ts:
                AddRef(ts.ElementType);
                if (r is RequiredModifierType rq) AddRef(rq.ModifierType);
                if (r is OptionalModifierType oq) AddRef(oq.ModifierType);
                return;
        }
        TypeDefinition d = SafeResolve(r);
        if (d == null) throw new InvalidOperationException("cannot resolve " + r.FullName + " in " + r.Scope);
        if (IsSelf(d)) return;
        Add(d);
    }

    static bool Visible(MethodDefinition m)
    {
        return m.IsPublic || m.IsFamily || m.IsFamilyOrAssembly;
    }

    static bool Visible(FieldDefinition f)
    {
        return f.IsPublic || f.IsFamily || f.IsFamilyOrAssembly;
    }

    internal static void AddMember(IMemberDefinition def, bool overloads)
    {
        TypeDefinition owner = def.DeclaringType;
        if (owner == null || IsSelf(owner)) return;
        Need n = Add(owner);
        if (def is MethodDefinition md)
        {
            if (md.IsGetter || md.IsSetter)
            {
                PropertyDefinition p = owner.Properties.FirstOrDefault(x => x.GetMethod == md || x.SetMethod == md);
                if (p != null) { AddProperty(p); return; }
            }
            if (md.IsAddOn || md.IsRemoveOn)
            {
                EventDefinition e = owner.Events.FirstOrDefault(x => x.AddMethod == md || x.RemoveMethod == md);
                if (e != null) { AddEvent(e); return; }
            }
            // An overload taking a pointer is callable only from unsafe code, which the plugin is
            // not (no -unsafe): it can never be the one a call binds to.
            if (!overloads && HasPointer(md)) return;
            if (!n.Members.Add(md) && !overloads) return;
            _changed = true;
            if (overloads && !md.IsConstructor)
                foreach (MethodDefinition o in owner.Methods)
                    if (o.Name == md.Name && o != md && Visible(o)) AddMember(o, false);
            // C# needs both halves of a comparison operator.
            string pair = PairOf(md.Name);
            if (pair != null)
                foreach (MethodDefinition o in owner.Methods)
                    if (o.Name == pair && SameParams(o, md)) AddMember(o, false);
            return;
        }
        if (n.Members.Add(def)) _changed = true;
    }

    static bool HasPointer(MethodDefinition m)
    {
        return IsPointer(m.ReturnType) || m.Parameters.Any(p => IsPointer(p.ParameterType));
    }

    static bool IsPointer(TypeReference t)
    {
        for (; t is TypeSpecification ts; t = ts.ElementType)
            if (t is PointerType) return true;
        return false;
    }

    static string PairOf(string op)
    {
        switch (op)
        {
            case "op_Equality": return "op_Inequality";
            case "op_Inequality": return "op_Equality";
            case "op_LessThan": return "op_GreaterThan";
            case "op_GreaterThan": return "op_LessThan";
            case "op_LessThanOrEqual": return "op_GreaterThanOrEqual";
            case "op_GreaterThanOrEqual": return "op_LessThanOrEqual";
            case "op_True": return "op_False";
            case "op_False": return "op_True";
        }
        return null;
    }

    static void AddProperty(PropertyDefinition p)
    {
        Need n = Add(p.DeclaringType);
        if (n.Members.Add(p)) _changed = true;
    }

    static void AddEvent(EventDefinition e)
    {
        Need n = Add(e.DeclaringType);
        if (n.Members.Add(e)) _changed = true;
    }

    /// <summary>One closure step for a declared type: what its declaration needs declared too.</summary>
    static void Close(Need n)
    {
        TypeDefinition t = n.Def;
        if (t.DeclaringType != null) Add(t.DeclaringType);
        if (t.BaseType != null) AddRef(t.BaseType);
        foreach (GenericParameter g in t.GenericParameters)
            foreach (GenericParameterConstraint c in g.Constraints) AddRef(c.ConstraintType);
        foreach (InterfaceImplementation i in Writer.InterfacesOf(t, _need)) AddRef(i.InterfaceType);
        if (Writer.IsDelegate(t))
        {
            MethodDefinition invoke = t.Methods.First(m => m.Name == "Invoke");
            AddSig(invoke);
        }
        if (t.IsEnum) return;
        // Constants: the plugin inlines them (no MemberRef), so declare every visible one.
        foreach (FieldDefinition f in t.Fields)
            if (f.HasConstant && f.IsLiteral && Visible(f) && n.Members.Add(f)) _changed = true;
        // A struct is declared with every visible instance field (definite assignment and
        // "is it empty" depend on them).
        if (t.IsValueType)
            foreach (FieldDefinition f in t.Fields)
                if (!f.IsStatic && Visible(f) && n.Members.Add(f)) _changed = true;
        if (t.IsInterface && n.AllMembers)
        {
            foreach (MethodDefinition m in t.Methods) AddMember(m, false);
        }
        // An implemented stand-in interface is implemented explicitly, so all its members are needed.
        foreach (InterfaceImplementation i in Writer.InterfacesOf(t, _need))
        {
            TypeDefinition id = SafeResolve(i.InterfaceType);
            if (id != null && !IsSelf(id) && !Add(id).AllMembers) { Add(id).AllMembers = true; _changed = true; }
        }
        foreach (IMemberDefinition m in n.Members.ToList())
        {
            switch (m)
            {
                case MethodDefinition md:
                    AddSig(md);
                    // `this` on a parameter makes the compiler emit [Extension], so it must be
                    // declared where the real assembly finds it.
                    foreach (CustomAttribute a in md.CustomAttributes)
                        if (a.AttributeType.FullName == ExtensionAttribute)
                        {
                            AddRef(a.AttributeType);
                            AddMember(a.Constructor.Resolve(), false);
                        }
                    if (md.IsVirtual && !md.IsNewSlot && !t.IsInterface)
                    {
                        MethodDefinition b = FindOverridden(t, md);
                        if (b != null && !IsSelf(b.DeclaringType)) AddMember(b, false);
                    }
                    break;
                case FieldDefinition fd:
                    AddRef(fd.FieldType);
                    break;
                case PropertyDefinition pd:
                    AddRef(pd.PropertyType);
                    foreach (ParameterDefinition p in pd.Parameters) AddRef(p.ParameterType);
                    MethodDefinition acc = pd.GetMethod ?? pd.SetMethod;
                    if (acc != null && acc.IsVirtual && !acc.IsNewSlot && !t.IsInterface)
                    {
                        MethodDefinition b = FindOverridden(t, acc);
                        if (b != null && !IsSelf(b.DeclaringType)) AddMember(b, false);
                    }
                    break;
                case EventDefinition ed:
                    AddRef(ed.EventType);
                    break;
            }
        }
        // The base class's constructor needs nothing here (this block has no effect): Ctors gives every
        // non-static class one to chain to.
        if (!t.IsInterface && !t.IsValueType && t.BaseType != null)
        {
            TypeDefinition b = SafeResolve(t.BaseType);
            if (b != null && !IsSelf(b) && _need.ContainsKey(b)) { }
        }
    }

    internal const string ExtensionAttribute = "System.Runtime.CompilerServices.ExtensionAttribute";

    static void AddSig(MethodDefinition m)
    {
        AddRef(m.ReturnType);
        foreach (ParameterDefinition p in m.Parameters) AddRef(p.ParameterType);
        foreach (GenericParameter g in m.GenericParameters)
            foreach (GenericParameterConstraint c in g.Constraints) AddRef(c.ConstraintType);
    }

    internal static void Warn(string s)
    {
        _warnings.Add(s);
    }

    // ----- writing C# -----

    sealed class Writer
    {
        readonly string _asm;
        public readonly HashSet<string> Deps = new HashSet<string>(StringComparer.Ordinal);
        readonly StringBuilder _o = new StringBuilder();

        public Writer(string asm) { _asm = asm; }

        public static bool IsDelegate(TypeDefinition t)
        {
            return t.BaseType != null && t.BaseType.FullName == "System.MulticastDelegate";
        }

        /// <summary>The interfaces a declaration lists: the public ones that are declared too.
        /// Others are left out (nothing the plugin does needs them).</summary>
        public static List<InterfaceImplementation> InterfacesOf(TypeDefinition t, Dictionary<TypeDefinition, Need> need)
        {
            var list = new List<InterfaceImplementation>();
            foreach (InterfaceImplementation i in t.Interfaces)
            {
                TypeDefinition d = SafeResolve(i.InterfaceType);
                if (d == null) continue;
                if (d.IsNotPublic || (d.IsNested && !d.IsNestedPublic)) continue;
                if (IsSelf(d) || need.ContainsKey(d)) list.Add(i);
            }
            return list;
        }

        public string Write(List<Need> needs)
        {
            var body = new StringBuilder();
            var top = needs.Where(n => n.Def.DeclaringType == null)
                .OrderBy(n => n.Def.Namespace, StringComparer.Ordinal).ThenBy(n => n.Def.Name, StringComparer.Ordinal).ToList();
            foreach (var ns in top.GroupBy(n => n.Def.Namespace))
            {
                string indent = "";
                if (!string.IsNullOrEmpty(ns.Key))
                {
                    body.Append("namespace ").Append(ns.Key).Append("\n{\n");
                    indent = "    ";
                }
                foreach (Need n in ns) TypeDecl(body, indent, n);
                if (!string.IsNullOrEmpty(ns.Key)) body.Append("}\n");
            }
            AssemblyDefinition asm = needs[0].Def.Module.Assembly;
            // Every stand-in derives from the corlib's System.Object and uses its DBNull marker.
            Deps.Add(needs[0].Def.Module.TypeSystem.Object.Resolve().Module.Assembly.Name.Name);
            Deps.Remove(_asm);
            var head = new StringBuilder();
            head.Append("// SPDX-License-Identifier: LicenseRef-vam-mcp-1.0\n");
            head.Append("// Stand-in for ").Append(_asm).Append(' ').Append(asm.Name.Version).Append(", to build the plugin without VaM: DECLARATIONS ONLY\n");
            head.Append("// (names, signatures, constants), no code: every body is `throw null` or empty. Generated by\n");
            head.Append("// python scripts/plugin_refs.py record from the build against VaM's real assemblies: do not\n");
            head.Append("// edit by hand. See bepinex/refs/README.md.\n");
            head.Append("// stand-in: ").Append(_asm).Append('\n');
            head.Append("// needs: ").Append(Deps.Count == 0 ? "-" : string.Join(" ", Deps.OrderBy(d => d, StringComparer.Ordinal))).Append('\n');
            head.Append("// publickey: ").Append(asm.Name.HasPublicKey ? Fmt.Bytes(asm.Name.PublicKey) : "-").Append('\n');
            head.Append("// metadataversion: ").Append(asm.MainModule.RuntimeVersion).Append('\n');
            head.Append("#pragma warning disable\n");
            head.Append("[assembly: global::System.Reflection.AssemblyVersion(\"").Append(asm.Name.Version).Append("\")]\n");
            return head.ToString() + body.ToString();
        }

        Need NeedOf(TypeDefinition t)
        {
            Need n;
            return _need.TryGetValue(t, out n) ? n : null;
        }

        void TypeDecl(StringBuilder o, string ind, Need n)
        {
            TypeDefinition t = n.Def;
            string access = TypeAccess(t);
            if (IsDelegate(t))
            {
                MethodDefinition invoke = t.Methods.First(m => m.Name == "Invoke");
                o.Append(ind).Append(access).Append(" delegate ").Append(Ret(invoke)).Append(' ').Append(Id(Bare(t.Name)))
                    .Append(GenericDecl(t)).Append('(').Append(Params(invoke, null)).Append(')').Append(Where(t.GenericParameters, false)).Append(";\n");
                return;
            }
            if (t.IsEnum)
            {
                FieldDefinition valueField = t.Fields.First(f => !f.IsStatic);
                AttrsOfType(o, ind, t);
                o.Append(ind).Append(access).Append(" enum ").Append(Id(t.Name)).Append(" : ").Append(Cs(valueField.FieldType, null)).Append("\n").Append(ind).Append("{\n");
                foreach (FieldDefinition f in t.Fields.Where(f => f.IsStatic && f.HasConstant))
                    o.Append(ind).Append("    ").Append(Id(f.Name)).Append(" = ").Append(Literal(f.Constant, valueField.FieldType, null)).Append(",\n");
                o.Append(ind).Append("}\n");
                return;
            }
            string kind = t.IsInterface ? "interface" : t.IsValueType ? "struct" : "class";
            string mods = "";
            if (kind == "class")
            {
                if (t.IsAbstract && t.IsSealed) mods = " static";
                else if (t.IsAbstract) mods = " abstract";
                else if (t.IsSealed) mods = " sealed";
            }
            var bases = new List<string>();
            if (kind == "class" && t.BaseType != null && t.BaseType.FullName != "System.Object") bases.Add(Cs(t.BaseType, null));
            var ifaces = InterfacesOf(t, _need);
            foreach (InterfaceImplementation i in ifaces) bases.Add(Cs(i.InterfaceType, null));
            AttrsOfType(o, ind, t);
            o.Append(ind).Append(access).Append(mods).Append(' ').Append(kind).Append(' ').Append(Id(Bare(t.Name))).Append(GenericDecl(t));
            if (bases.Count > 0) o.Append(" : ").Append(string.Join(", ", bases));
            o.Append(Where(t.GenericParameters, false)).Append('\n').Append(ind).Append("{\n");
            string mi = ind + "    ";

            foreach (FieldDefinition f in n.Members.OfType<FieldDefinition>().OrderBy(f => f.Name, StringComparer.Ordinal)) Field(o, mi, t, f);
            if (t.IsValueType && !IsCorlibPrimitive(t))
            {
                // A struct's private fields cannot be declared (their types may be internal), but
                // what they ARE changes the IL compiled against the struct: an iterator clears a
                // hoisted struct only when it holds a reference or a type parameter. One
                // placeholder per private field keeps that the same as the real struct.
                int k = 0;
                foreach (FieldDefinition f in t.Fields.Where(f => !f.IsStatic && !Visible(f)))
                    o.Append(mi).Append("private ").Append(Shape(f.FieldType, 0)).Append(" _stand_in_private_").Append(k++).Append(";\n");
            }
            Ctors(o, mi, t, n);
            foreach (PropertyDefinition p in n.Members.OfType<PropertyDefinition>().OrderBy(p => p.Name, StringComparer.Ordinal)) Property(o, mi, t, p);
            foreach (EventDefinition e in n.Members.OfType<EventDefinition>().OrderBy(e => e.Name, StringComparer.Ordinal)) Event(o, mi, t, e);
            foreach (MethodDefinition m in n.Members.OfType<MethodDefinition>().Where(m => !m.IsConstructor)
                .OrderBy(m => m.Name, StringComparer.Ordinal).ThenBy(m => Program.SigKey(m), StringComparer.Ordinal))
                Method(o, mi, t, m);
            if (!t.IsInterface)
                foreach (InterfaceImplementation i in ifaces) ExplicitImpls(o, mi, t, n, i.InterfaceType);
            foreach (TypeDefinition nested in t.NestedTypes.OrderBy(x => x.Name, StringComparer.Ordinal))
            {
                Need nn = NeedOf(nested);
                if (nn != null) TypeDecl(o, mi, nn);
            }
            o.Append(ind).Append("}\n");
        }

        void AttrsOfType(StringBuilder o, string ind, TypeDefinition t)
        {
            foreach (CustomAttribute a in t.CustomAttributes)
            {
                string name = a.AttributeType.FullName;
                if (name == "System.AttributeUsageAttribute")
                {
                    o.Append(ind).Append("[global::System.AttributeUsage((global::System.AttributeTargets)")
                        .Append(Convert.ToInt32(a.ConstructorArguments[0].Value, CultureInfo.InvariantCulture));
                    foreach (CustomAttributeNamedArgument p in a.Properties)
                        o.Append(", ").Append(p.Name).Append(" = ").Append((bool)p.Argument.Value ? "true" : "false");
                    o.Append(")]\n");
                }
                else if (name == "System.Reflection.DefaultMemberAttribute") { }
            }
        }

        /// <summary>The placeholder type for a private struct field: its type parameter, `object`
        /// when it holds a reference, `int` when it holds none.</summary>
        static string Shape(TypeReference t, int depth)
        {
            if (t is GenericParameter gp) return Id(gp.Name);
            return HoldsReference(t, depth) ? "object" : "int";
        }

        static bool HoldsReference(TypeReference t, int depth)
        {
            if (t is GenericParameter) return true;
            if (t is PointerType) return false;
            if (t is TypeSpecification && !(t is GenericInstanceType) && !(t is RequiredModifierType) && !(t is OptionalModifierType)) return true;
            if (t is GenericInstanceType gi && gi.GenericArguments.Any(a => HoldsReference(a, depth + 1))) return true;
            TypeDefinition d = SafeResolve(t);
            if (d == null || !d.IsValueType) return true;
            if (d.IsEnum || IsCorlibPrimitive(d) || depth > 8) return false;
            return d.Fields.Any(f => !f.IsStatic && HoldsReference(f.FieldType, depth + 1));
        }

        //: The compiler gives these their layout itself; a field of their own type would be a cycle.
        static bool IsCorlibPrimitive(TypeDefinition t)
        {
            switch (t.FullName)
            {
                case "System.Boolean": case "System.Char": case "System.SByte": case "System.Byte":
                case "System.Int16": case "System.UInt16": case "System.Int32": case "System.UInt32":
                case "System.Int64": case "System.UInt64": case "System.Single": case "System.Double":
                case "System.IntPtr": case "System.UIntPtr": case "System.Void":
                    return t.Module.TypeSystem.CoreLibrary.Name == t.Module.Assembly.Name.Name || t.Module.Assembly.Name.Name == "mscorlib";
            }
            return false;
        }

        static string TypeAccess(TypeDefinition t)
        {
            if (!t.IsNested) return "public";
            if (t.IsNestedPublic) return "public";
            if (t.IsNestedFamily) return "protected";
            if (t.IsNestedFamilyOrAssembly) return "protected internal";
            return "internal";
        }

        static string Access(MethodDefinition m)
        {
            if (m.IsPublic) return "public";
            if (m.IsFamily) return "protected";
            if (m.IsFamilyOrAssembly) return "protected internal";
            return null;
        }

        static string Access(FieldDefinition f)
        {
            if (f.IsPublic) return "public";
            if (f.IsFamily) return "protected";
            if (f.IsFamilyOrAssembly) return "protected internal";
            return null;
        }

        void Field(StringBuilder o, string ind, TypeDefinition t, FieldDefinition f)
        {
            string access = Access(f);
            if (access == null) return;
            TypeReference ft = f.FieldType;
            bool isVolatile = false;
            if (ft is RequiredModifierType rq && rq.ModifierType.FullName == "System.Runtime.CompilerServices.IsVolatile")
            {
                isVolatile = true;
                ft = rq.ElementType;
            }
            if (f.IsLiteral)
            {
                o.Append(ind).Append(access).Append(" const ").Append(Cs(ft, null)).Append(' ').Append(Id(f.Name))
                    .Append(" = ").Append(Literal(f.Constant, ft, null)).Append(";\n");
                return;
            }
            o.Append(ind).Append(access);
            if (f.IsStatic) o.Append(" static");
            if (f.IsInitOnly) o.Append(" readonly");
            if (isVolatile) o.Append(" volatile");
            o.Append(' ').Append(Cs(ft, null)).Append(' ').Append(Id(f.Name)).Append(";\n");
        }

        /// <summary>The declared constructors, and the one a declared derived class chains to.
        /// Every non-static class gets a protected constructor that only stand-ins call (three
        /// DBNull parameters), so a derived stand-in always has a base constructor to chain to
        /// without changing which constructor a call in the plugin binds to.</summary>
        void Ctors(StringBuilder o, string ind, TypeDefinition t, Need n)
        {
            if (t.IsInterface) return;
            var ctors = n.Members.OfType<MethodDefinition>().Where(m => m.IsConstructor && !m.IsStatic)
                .OrderBy(m => Program.SigKey(m), StringComparer.Ordinal).ToList();
            string chain = "";
            if (!t.IsValueType && t.BaseType != null)
            {
                TypeDefinition b = SafeResolve(t.BaseType);
                chain = b != null && !IsSelf(b) ? " : base(null, null, null)" : "";
                if (b != null && IsSelf(b) && b.FullName != "System.Object" && !b.Methods.Any(m => m.IsConstructor && !m.IsStatic && m.Parameters.Count == 0 && (m.IsPublic || m.IsFamily || m.IsFamilyOrAssembly)))
                    Warn(t.FullName + ": its base " + b.FullName + ", in the plugin's own assembly, has no parameterless constructor");
            }
            if (!t.IsValueType && !(t.IsAbstract && t.IsSealed))
                o.Append(ind).Append("protected ").Append(Id(Bare(t.Name)))
                    .Append("(global::System.DBNull stand_in0, global::System.DBNull stand_in1, global::System.DBNull stand_in2)")
                    .Append(chain).Append(" { }\n");
            foreach (MethodDefinition c in ctors)
            {
                string access = Access(c);
                if (access == null) continue;
                o.Append(ind).Append(access).Append(' ').Append(Id(Bare(t.Name))).Append('(').Append(Params(c, null)).Append(')')
                    .Append(t.IsValueType ? "" : chain).Append(" { throw null; }\n");
            }
        }

        string Modifiers(TypeDefinition t, MethodDefinition m, out bool skip)
        {
            skip = false;
            string access = Access(m);
            if (access == null) { skip = true; return null; }
            if (t.IsInterface) return "";
            var sb = new StringBuilder(access);
            if (m.IsStatic) sb.Append(" static");
            else if (m.IsVirtual && !(m.IsFinal && m.IsNewSlot))
            {
                MethodDefinition overridden = m.IsNewSlot ? null : FindOverridden(t, m);
                if (overridden != null) sb.Append(m.IsFinal ? " sealed override" : " override");
                else if (!t.IsSealed && !t.IsValueType) sb.Append(" virtual");
            }
            return sb.ToString();
        }

        void Method(StringBuilder o, string ind, TypeDefinition t, MethodDefinition m)
        {
            if (m.Name.IndexOf('<') >= 0 || m.Name.IndexOf('.') > 0) { Warn("skipped " + m.FullName); return; }
            bool skip;
            string mods = Modifiers(t, m, out skip);
            if (skip) return;
            string op = Operator(m);
            string body = t.IsInterface ? ";" : " { throw null; }";
            o.Append(ind);
            if (mods.Length > 0) o.Append(mods).Append(' ');
            if (op != null)
            {
                if (m.Name == "op_Implicit" || m.Name == "op_Explicit")
                    o.Append(op).Append(" operator ").Append(Ret(m));
                else
                    o.Append(Ret(m)).Append(" operator ").Append(op);
                o.Append('(').Append(Params(m, null)).Append(')').Append(body).Append('\n');
                return;
            }
            bool isOverride = mods.Contains("override");
            o.Append(Ret(m)).Append(' ').Append(Id(m.Name)).Append(GenericDecl(m)).Append('(').Append(Params(m, null)).Append(')')
                .Append(isOverride ? "" : Where(m.GenericParameters, false)).Append(body).Append('\n');
        }

        static string Operator(MethodDefinition m)
        {
            if (!m.IsSpecialName || !m.IsStatic || !m.Name.StartsWith("op_", StringComparison.Ordinal)) return null;
            int n = m.Parameters.Count;
            switch (m.Name)
            {
                case "op_Implicit": return "implicit";
                case "op_Explicit": return "explicit";
                case "op_Addition": return "+";
                case "op_Subtraction": return "-";
                case "op_Multiply": return "*";
                case "op_Division": return "/";
                case "op_Modulus": return "%";
                case "op_UnaryNegation": return "-";
                case "op_UnaryPlus": return "+";
                case "op_Equality": return "==";
                case "op_Inequality": return "!=";
                case "op_LessThan": return "<";
                case "op_GreaterThan": return ">";
                case "op_LessThanOrEqual": return "<=";
                case "op_GreaterThanOrEqual": return ">=";
                case "op_LogicalNot": return "!";
                case "op_True": return "true";
                case "op_False": return "false";
                case "op_BitwiseAnd": return "&";
                case "op_BitwiseOr": return "|";
                case "op_ExclusiveOr": return "^";
                case "op_OnesComplement": return "~";
                case "op_LeftShift": return "<<";
                case "op_RightShift": return ">>";
                case "op_Increment": return "++";
                case "op_Decrement": return "--";
            }
            return null;
        }

        void Property(StringBuilder o, string ind, TypeDefinition t, PropertyDefinition p)
        {
            MethodDefinition get = p.GetMethod != null && Access(p.GetMethod) != null ? p.GetMethod : null;
            MethodDefinition set = p.SetMethod != null && Access(p.SetMethod) != null ? p.SetMethod : null;
            if (get == null && set == null) return;
            MethodDefinition main = get ?? set;
            bool skip;
            string mods = Modifiers(t, main, out skip);
            if (skip) return;
            string pAccess = Access(main);
            if (get != null && set != null && Rank(Access(set)) > Rank(Access(get)))
            {
                main = set;
                mods = Modifiers(t, set, out skip);
                pAccess = Access(set);
            }
            // An indexer's accessors are get_<name>: String's is "Chars", so get_Chars, not get_Item.
            if (p.HasParameters && p.Name != "Item" && !mods.Contains("override"))
                o.Append(ind).Append("[global::System.Runtime.CompilerServices.IndexerName(").Append(Quote(p.Name)).Append(")]\n");
            o.Append(ind);
            if (mods.Length > 0) o.Append(mods).Append(' ');
            o.Append(Cs(p.PropertyType, null)).Append(' ');
            if (p.HasParameters)
                o.Append("this[").Append(Params(main == get ? get : set, null, main == set ? 1 : 0)).Append(']');
            else
                o.Append(Id(p.Name));
            o.Append(" {");
            if (get != null)
            {
                string a = Access(get) != pAccess ? Access(get) + " " : "";
                o.Append(' ').Append(t.IsInterface ? "get;" : a + "get { throw null; }");
            }
            if (set != null)
            {
                string a = Access(set) != pAccess ? Access(set) + " " : "";
                o.Append(' ').Append(t.IsInterface ? "set;" : a + "set { }");
            }
            o.Append(" }\n");
        }

        static int Rank(string access)
        {
            switch (access)
            {
                case "public": return 3;
                case "protected internal": return 2;
                case "protected": return 1;
            }
            return 0;
        }

        void Event(StringBuilder o, string ind, TypeDefinition t, EventDefinition e)
        {
            MethodDefinition add = e.AddMethod;
            if (add == null) return;
            bool skip;
            string mods = Modifiers(t, add, out skip);
            if (skip) return;
            o.Append(ind);
            if (mods.Length > 0) o.Append(mods).Append(' ');
            o.Append("event ").Append(Cs(e.EventType, null)).Append(' ').Append(Id(e.Name))
                .Append(t.IsInterface ? ";\n" : " { add { } remove { } }\n");
        }

        /// <summary>Every member of an interface the declaration lists, implemented explicitly (so it
        /// changes no lookup on the class itself).</summary>
        void ExplicitImpls(StringBuilder o, string ind, TypeDefinition t, Need n, TypeReference iface)
        {
            TypeDefinition id = SafeResolve(iface);
            if (id == null) return;
            var map = new Dictionary<GenericParameter, string>();
            if (iface is GenericInstanceType gi)
                for (int i = 0; i < gi.GenericArguments.Count; i++) map[id.GenericParameters[i]] = Cs(gi.GenericArguments[i], null);
            string ifName = Cs(iface, null);
            foreach (MethodDefinition m in id.Methods)
            {
                if (m.IsGetter || m.IsSetter || m.IsAddOn || m.IsRemoveOn) continue;
                o.Append(ind).Append(Cs(m.ReturnType, map)).Append(' ').Append(ifName).Append('.').Append(Id(m.Name))
                    .Append(GenericDecl(m)).Append('(').Append(Params(m, map)).Append(") { throw null; }\n");
            }
            foreach (PropertyDefinition p in id.Properties)
            {
                o.Append(ind).Append(Cs(p.PropertyType, map)).Append(' ').Append(ifName).Append('.');
                if (p.HasParameters)
                    o.Append("this[").Append(Params(p.GetMethod ?? p.SetMethod, map, p.GetMethod == null ? 1 : 0)).Append(']');
                else
                    o.Append(Id(p.Name));
                o.Append(" {");
                if (p.GetMethod != null) o.Append(" get { throw null; }");
                if (p.SetMethod != null) o.Append(" set { }");
                o.Append(" }\n");
            }
            foreach (EventDefinition e in id.Events)
                o.Append(ind).Append("event ").Append(Cs(e.EventType, map)).Append(' ').Append(ifName).Append('.')
                    .Append(Id(e.Name)).Append(" { add { } remove { } }\n");
            foreach (InterfaceImplementation sub in id.Interfaces) AddDep(sub.InterfaceType);
        }

        string Ret(MethodDefinition m)
        {
            return Cs(m.ReturnType, null);
        }

        string Params(MethodDefinition m, Dictionary<GenericParameter, string> map, int dropLast = 0)
        {
            var parts = new List<string>();
            int count = m.Parameters.Count - dropLast;
            for (int i = 0; i < count; i++)
            {
                ParameterDefinition p = m.Parameters[i];
                var sb = new StringBuilder();
                CustomAttribute ext = i == 0 && m.IsStatic
                    ? m.CustomAttributes.FirstOrDefault(a => a.AttributeType.FullName == ExtensionAttribute) : null;
                if (ext != null)
                {
                    sb.Append("this ");
                    AddDep(ext.AttributeType);
                }
                TypeReference pt = p.ParameterType;
                if (pt is ByReferenceType br)
                {
                    sb.Append(p.IsOut && !p.IsIn ? "out " : "ref ");
                    pt = br.ElementType;
                }
                if (p.CustomAttributes.Any(a => a.AttributeType.FullName == "System.ParamArrayAttribute")) sb.Append("params ");
                else if (p.IsOptional && !p.HasConstant && !(p.ParameterType is ByReferenceType))
                    sb.Insert(0, "[global::System.Runtime.InteropServices.Optional] ");
                sb.Append(Cs(pt, map)).Append(' ').Append(string.IsNullOrEmpty(p.Name) ? "p" + i : Id(p.Name));
                if (p.HasConstant && !(p.ParameterType is ByReferenceType)) sb.Append(" = ").Append(Literal(p.Constant, pt, map));
                parts.Add(sb.ToString());
            }
            return string.Join(", ", parts);
        }

        string GenericDecl(IGenericParameterProvider p)
        {
            var own = OwnGenericParams(p);
            return own.Count == 0 ? "" : "<" + string.Join(", ", own.Select(g => Id(g.Name))) + ">";
        }

        static List<GenericParameter> OwnGenericParams(IGenericParameterProvider p)
        {
            var all = p.GenericParameters.ToList();
            if (p is TypeDefinition t && t.DeclaringType != null)
                return all.Skip(t.DeclaringType.GenericParameters.Count).ToList();
            return all;
        }

        string Where(IList<GenericParameter> ps, bool unused)
        {
            var sb = new StringBuilder();
            foreach (GenericParameter g in ps)
            {
                var c = new List<string>();
                if (g.HasNotNullableValueTypeConstraint) c.Add("struct");
                else if (g.HasReferenceTypeConstraint) c.Add("class");
                foreach (GenericParameterConstraint k in g.Constraints)
                {
                    string full = k.ConstraintType.FullName;
                    if (full == "System.ValueType" && g.HasNotNullableValueTypeConstraint) continue;
                    if (full == "System.Object") continue;
                    c.Add(Cs(k.ConstraintType, null));
                }
                if (g.HasDefaultConstructorConstraint && !g.HasNotNullableValueTypeConstraint) c.Add("new()");
                if (c.Count > 0) sb.Append(" where ").Append(Id(g.Name)).Append(" : ").Append(string.Join(", ", c));
            }
            return sb.ToString();
        }

        void AddDep(TypeReference r)
        {
            TypeDefinition d = SafeResolve(r);
            if (d != null && !IsSelf(d)) Deps.Add(AsmOf(d));
        }

        /// <summary>A type as C# source: fully qualified with global::, generic arguments mapped.</summary>
        string Cs(TypeReference r, Dictionary<GenericParameter, string> map)
        {
            switch (r)
            {
                case GenericParameter gp:
                    string mapped;
                    if (map != null && map.TryGetValue(gp, out mapped)) return mapped;
                    return Id(gp.Name);
                case ArrayType at:
                    return Cs(at.ElementType, map) + "[" + new string(',', at.Rank - 1) + "]";
                case ByReferenceType br:
                    return Cs(br.ElementType, map);
                case PointerType pt:
                    Warn("pointer type " + r.FullName);
                    return Cs(pt.ElementType, map) + "*";
                case RequiredModifierType rq:
                    return Cs(rq.ElementType, map);
                case OptionalModifierType oq:
                    return Cs(oq.ElementType, map);
                case GenericInstanceType gi:
                    return Named(gi.ElementType, gi.GenericArguments.Select(a => Cs(a, map)).ToList());
            }
            if (r.FullName == "System.Void") return "void";
            if (r.HasGenericParameters)  // an open generic named in its own declaration's context
                return Named(r, r.GenericParameters.Select(g => Id(g.Name)).ToList());
            return Named(r, new List<string>());
        }

        /// <summary>A (possibly nested) type with its generic arguments: metadata gives a nested
        /// type of a generic type ALL the arguments (Dictionary`2/Enumerator takes 2); C# writes
        /// the outer's on the outer (Dictionary&lt;K, V&gt;.Enumerator).</summary>
        string Named(TypeReference t, List<string> args)
        {
            AddDep(t);
            int outer = t.DeclaringType == null ? 0 : TotalArity(t.DeclaringType);
            string prefix = t.DeclaringType != null
                ? Named(t.DeclaringType, args.Take(Math.Min(outer, args.Count)).ToList()) + "."
                : "global::" + (string.IsNullOrEmpty(t.Namespace) ? "" : t.Namespace + ".");
            var mine = args.Skip(Math.Min(outer, args.Count)).ToList();
            return prefix + Id(Bare(t.Name)) + (mine.Count > 0 ? "<" + string.Join(", ", mine) + ">" : "");
        }

        static int TotalArity(TypeReference t)
        {
            int own = 0;
            int tick = t.Name.IndexOf('`');
            if (tick >= 0) own = int.Parse(t.Name.Substring(tick + 1), CultureInfo.InvariantCulture);
            return own + (t.DeclaringType == null ? 0 : TotalArity(t.DeclaringType));
        }

        static string Bare(string name)
        {
            int tick = name.IndexOf('`');
            return tick < 0 ? name : name.Substring(0, tick);
        }

        string Literal(object v, TypeReference type, Dictionary<GenericParameter, string> map)
        {
            TypeDefinition td = SafeResolve(type);
            if (v == null)
            {
                if (td != null && td.IsValueType) return "default(" + Cs(type, map) + ")";
                return "null";
            }
            if (td != null && td.IsEnum)
            {
                string raw = Convert.ToString(v, CultureInfo.InvariantCulture);
                return "(" + Cs(type, map) + ")(" + raw + ")";
            }
            switch (v)
            {
                case bool b: return b ? "true" : "false";
                case string s: return Quote(s);
                case char c: return "'\\u" + ((int)c).ToString("x4") + "'";
                // Expressions, not System.Single.NaN and the like: inside the corlib's own Single
                // those names ARE the constants being declared (a circular definition).
                case float f:
                    if (float.IsNaN(f)) return "(0.0f / 0.0f)";
                    if (float.IsPositiveInfinity(f)) return "(1.0f / 0.0f)";
                    if (float.IsNegativeInfinity(f)) return "(-1.0f / 0.0f)";
                    return f.ToString("R", CultureInfo.InvariantCulture) + "f";
                case double d:
                    if (double.IsNaN(d)) return "(0.0d / 0.0d)";
                    if (double.IsPositiveInfinity(d)) return "(1.0d / 0.0d)";
                    if (double.IsNegativeInfinity(d)) return "(-1.0d / 0.0d)";
                    return d.ToString("R", CultureInfo.InvariantCulture) + "d";
                case long l: return l == long.MinValue ? "(-9223372036854775807L - 1L)" : l.ToString(CultureInfo.InvariantCulture) + "L";
                case ulong ul: return ul.ToString(CultureInfo.InvariantCulture) + "UL";
                case uint ui: return ui.ToString(CultureInfo.InvariantCulture) + "U";
                case int i: return i == int.MinValue ? "(-2147483647 - 1)" : i.ToString(CultureInfo.InvariantCulture);
                case short sh: return "(short)(" + sh.ToString(CultureInfo.InvariantCulture) + ")";
                case ushort us: return "(ushort)" + us.ToString(CultureInfo.InvariantCulture);
                case byte by: return "(byte)" + by.ToString(CultureInfo.InvariantCulture);
                case sbyte sb: return "(sbyte)(" + sb.ToString(CultureInfo.InvariantCulture) + ")";
            }
            Warn("constant of type " + v.GetType());
            return Convert.ToString(v, CultureInfo.InvariantCulture);
        }

        static string Quote(string s)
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

        static readonly HashSet<string> Keywords = new HashSet<string>(StringComparer.Ordinal)
        {
            "abstract", "as", "base", "bool", "break", "byte", "case", "catch", "char", "checked", "class", "const",
            "continue", "decimal", "default", "delegate", "do", "double", "else", "enum", "event", "explicit", "extern",
            "false", "finally", "fixed", "float", "for", "foreach", "goto", "if", "implicit", "in", "int", "interface",
            "internal", "is", "lock", "long", "namespace", "new", "null", "object", "operator", "out", "override",
            "params", "private", "protected", "public", "readonly", "ref", "return", "sbyte", "sealed", "short",
            "sizeof", "stackalloc", "static", "string", "struct", "switch", "this", "throw", "true", "try", "typeof",
            "uint", "ulong", "unchecked", "unsafe", "ushort", "using", "virtual", "void", "volatile", "while",
        };

        static string Id(string name)
        {
            return Keywords.Contains(name) ? "@" + name : name;
        }
    }
}
