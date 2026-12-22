// SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
// Metadata-only existence checks for scripts/reflection_names.py.
//
//   ReflectionNames check <assembly.dll>          reads "kind|Type|member|sig" lines on stdin
//                                                  (kind: type, field, publicfield, method; a
//                                                  nested type is "Outer+Inner"; sig, for a method,
//                                                  is empty = exactly one overload, else
//                                                  ';'-separated alternatives of '~'-separated
//                                                  parameter types), prints each one MISSING.
//   ReflectionNames fieldtype <dll> <Type> <field> prints the field's declared type.
//   ReflectionNames methods <dll> <Type> <method>  prints the parameters of each overload.
//
// It reads metadata only (System.Reflection.Metadata) -- the assembly is never loaded or run.
using System;
using System.Collections.Generic;
using System.Collections.Immutable;
using System.IO;
using System.Reflection.Metadata;
using System.Reflection.PortableExecutable;

static class Program
{
    static int Main(string[] args)
    {
        if (args.Length < 2) { Console.Error.WriteLine("usage: check <dll> | fieldtype <dll> <type> <field>"); return 2; }
        using (var stream = File.OpenRead(args[1]))
        using (var pe = new PEReader(stream))
        {
            MetadataReader md = pe.GetMetadataReader();
            var types = new Dictionary<string, TypeDefinition>(StringComparer.Ordinal);
            foreach (TypeDefinitionHandle h in md.TypeDefinitions)
                types[FullName(md, h)] = md.GetTypeDefinition(h);

            if (args[0] == "fieldtype")
            {
                if (args.Length < 4) return 2;
                TypeDefinition t;
                if (!types.TryGetValue(args[2], out t)) { Console.WriteLine("?type"); return 1; }
                foreach (FieldDefinitionHandle fh in t.GetFields())
                {
                    FieldDefinition f = md.GetFieldDefinition(fh);
                    if (md.GetString(f.Name) != args[3]) continue;
                    Console.WriteLine(f.DecodeSignature(new Names(md), null));
                    return 0;
                }
                Console.WriteLine("?field");
                return 1;
            }
            if (args[0] == "methods")
            {
                // Authoring aid: every overload of a method, in the '~' form a target's sig uses.
                if (args.Length < 4) return 2;
                TypeDefinition t;
                if (!types.TryGetValue(args[2], out t)) { Console.WriteLine("?type"); return 1; }
                foreach (MethodDefinitionHandle mh in t.GetMethods())
                {
                    MethodDefinition m = md.GetMethodDefinition(mh);
                    if (md.GetString(m.Name) != args[3]) continue;
                    Console.WriteLine(string.Join("~", m.DecodeSignature(new Names(md), null).ParameterTypes));
                }
                return 0;
            }
            if (args[0] != "check") return 2;

            string line;
            while ((line = Console.In.ReadLine()) != null)
            {
                line = line.Trim();
                if (line.Length == 0) continue;
                string[] p = line.Split('|');
                if (p.Length != 4 || !Exists(md, types, p[0], p[1], p[2], p[3])) Console.WriteLine(line);
            }
            return 0;
        }
    }

    /// <summary>kind: type | field | publicfield | method. For a method, `sig` is either empty
    /// (looked up by NAME alone, which throws on overloads -- so exactly one must exist) or
    /// ';'-separated alternatives of '~'-separated parameter types, any of which may match.</summary>
    static bool Exists(MetadataReader md, Dictionary<string, TypeDefinition> types, string kind,
                       string typeName, string member, string sig)
    {
        TypeDefinition t;
        if (!types.TryGetValue(typeName, out t)) return false;
        if (kind == "type") return true;
        if (kind == "field" || kind == "publicfield")
        {
            foreach (FieldDefinitionHandle h in t.GetFields())
            {
                FieldDefinition f = md.GetFieldDefinition(h);
                if (md.GetString(f.Name) != member) continue;
                if (kind == "field") return true;
                return (f.Attributes & System.Reflection.FieldAttributes.FieldAccessMask)
                    == System.Reflection.FieldAttributes.Public;
            }
            return false;
        }
        if (kind == "method")
        {
            var overloads = new List<string>();
            foreach (MethodDefinitionHandle h in t.GetMethods())
            {
                MethodDefinition m = md.GetMethodDefinition(h);
                if (md.GetString(m.Name) != member) continue;
                MethodSignature<string> s = m.DecodeSignature(new Names(md), null);
                overloads.Add(string.Join("~", s.ParameterTypes));
            }
            if (sig.Length == 0) return overloads.Count == 1;
            foreach (string alternative in sig.Split(';'))
                if (overloads.Contains(alternative)) return true;
            return false;
        }
        return false;
    }

    static string FullName(MetadataReader md, TypeDefinitionHandle h)
    {
        TypeDefinition t = md.GetTypeDefinition(h);
        string name = md.GetString(t.Name);
        TypeDefinitionHandle outer = t.GetDeclaringType();
        if (!outer.IsNil) return FullName(md, outer) + "+" + name;
        string ns = md.GetString(t.Namespace);
        return ns.Length == 0 ? name : ns + "." + name;
    }

    /// <summary>Type names as text, enough to read a field's declared type.</summary>
    sealed class Names : ISignatureTypeProvider<string, object>
    {
        readonly MetadataReader md;
        public Names(MetadataReader md) { this.md = md; }
        public string GetPrimitiveType(PrimitiveTypeCode c) { return c.ToString(); }
        public string GetTypeFromDefinition(MetadataReader r, TypeDefinitionHandle h, byte k) { return FullName(r, h); }
        public string GetTypeFromReference(MetadataReader r, TypeReferenceHandle h, byte k)
        {
            TypeReference t = r.GetTypeReference(h);
            string ns = r.GetString(t.Namespace);
            string n = r.GetString(t.Name);
            return ns.Length == 0 ? n : ns + "." + n;
        }
        public string GetTypeFromSpecification(MetadataReader r, object c, TypeSpecificationHandle h, byte k)
        {
            return r.GetTypeSpecification(h).DecodeSignature(this, c);
        }
        public string GetSZArrayType(string e) { return e + "[]"; }
        public string GetArrayType(string e, ArrayShape s) { return e + "[,]"; }
        public string GetByReferenceType(string e) { return e + "&"; }
        public string GetPointerType(string e) { return e + "*"; }
        public string GetGenericInstantiation(string g, ImmutableArray<string> a) { return g + "<" + string.Join(",", a) + ">"; }
        public string GetGenericTypeParameter(object c, int i) { return "!" + i; }
        public string GetGenericMethodParameter(object c, int i) { return "!!" + i; }
        public string GetFunctionPointerType(MethodSignature<string> s) { return "fnptr"; }
        public string GetModifiedType(string m, string u, bool req) { return u; }
        public string GetPinnedType(string e) { return e; }
    }
}
