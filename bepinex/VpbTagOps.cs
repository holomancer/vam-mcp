// SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
//
// VPB's gallery USER TAGS, as a first-party adapter (`vam_adapter_vpb_*`).
//
// WHY REFLECTION, AND WHY THESE MEMBERS. VPB keeps the gallery's tags in its internal static
// `VPB.VpbLocalDatabase` (SQLite). Nothing about it is public: the public `VPB.TagsManager` is a
// LEGACY UserTags.json store the gallery editor does not use, so wrapping it would read and write
// the wrong tags. VPB is usually absent, so a hard reference would stop the bridge loading for
// everyone without it -- the same unavoidable case as the on-demand loader in ContentOps.
//
// ONLY METHODS WHOSE ARGUMENTS THE BRIDGE CAN NAME are bound here, so these ops read through the
// per-category load: a plain Dictionary<string, HashSet<string>> keyed
// `pkgUid + U+001F + internalPath` (VPB's FormatCatMemRowLookupKey, read from its IL). The calls
// that fill a List<> of VPB's own struct are in VpbTagCategoryOps.cs, which says how it builds one.
//
// Members copied from a Cecil probe of VPB.dll 0.32.688; tests/csharp/FakeVpb.cs
// mirrors them so the real reflection below runs in CI. A member VPB renames shows up in
// `ping`'s vpb.tags.missing and the hub withdraws the tools rather than publishing broken ones.
//
// Keep ASCII, Mono-2.0/.NET-3.5, C#5.
using System;
using System.Collections;
using System.Collections.Generic;
using System.Reflection;
using SimpleJSON;

namespace VamMcp
{
    /// <summary>VPB's tag store, bound once. Every read throws when VPB fails; Assign and Remove
    /// return VPB's bool, and throw only when VPB throws. The dispatcher turns a throw into
    /// provider_error.</summary>
    internal sealed class VpbTagBinding
    {
        internal const char KeySeparator = (char)31;

        public bool Available { get { return Missing.Count == 0; } }
        public readonly List<string> Missing = new List<string>();

        internal MethodInfo ReadNames, LoadCategory_, TagsForRow_, Assign_, Remove_, IsPseudo;
        internal FieldInfo Singleton, CategoryList;

        object Call(MethodInfo m, object[] args)
        {
            try { return m.Invoke(null, args); }
            catch (TargetInvocationException e)
            {
                throw new InvalidOperationException(
                    "VPB threw: " + (e.InnerException != null ? e.InnerException.Message : e.Message));
            }
        }

        static bool IsTrue(object o) { return o is bool && (bool)o; }

        /// <summary>VPB's live gallery category titles: deduped, in VPB's order, minus VPB's own
        /// pseudo-categories.</summary>
        public List<string> Categories()
        {
            var outList = new List<string>();
            object hook = Singleton.GetValue(null);
            if (hook == null) throw new InvalidOperationException("VPB's gallery is not initialised");
            var list = CategoryList.GetValue(hook) as IEnumerable;
            if (list == null) throw new InvalidOperationException("VPB has no gallery category list");
            var seen = new HashSet<string>(StringComparer.Ordinal);
            foreach (object cat in list)
            {
                if (cat == null) continue;
                FieldInfo nameField = cat.GetType().GetField("name");
                if (nameField == null)
                    throw new InvalidOperationException("this VPB's gallery categories have no 'name' field");
                string name = nameField.GetValue(cat) as string;
                if (string.IsNullOrEmpty(name) || !seen.Add(name)) continue;
                if (IsTrue(Call(IsPseudo, new object[] { name }))) continue;
                outList.Add(name);
            }
            return outList;
        }

        public List<string> Vocabulary()
        {
            var names = new List<string>();
            if (!IsTrue(Call(ReadNames, new object[] { names })))
                throw new InvalidOperationException("VPB could not read its tag vocabulary");
            return names;
        }

        public Dictionary<string, HashSet<string>> LoadCategory(string category)
        {
            var rows = new Dictionary<string, HashSet<string>>(StringComparer.Ordinal);
            if (!IsTrue(Call(LoadCategory_, new object[] { category, rows })))
                throw new InvalidOperationException("VPB could not load the tags of category " + category);
            return rows;
        }

        public HashSet<string> TagsForRow(string category, string pkg, string path)
        {
            var tags = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
            if (!IsTrue(Call(TagsForRow_, new object[] { category, pkg, path, tags })))
                throw new InvalidOperationException("VPB could not read the item's tags");
            return tags;
        }

        public bool Assign(string category, string pkg, string path, List<string> tags, out int inserted)
        {
            var args = new object[] { category, pkg, path, tags, 0 };
            bool ok = IsTrue(Call(Assign_, args));
            inserted = args[4] is int ? (int)args[4] : 0;
            return ok;
        }

        public bool Remove(string category, string pkg, string path, List<string> tags, out int deleted)
        {
            var args = new object[] { category, pkg, path, tags, 0 };
            bool ok = IsTrue(Call(Remove_, args));
            deleted = args[4] is int ? (int)args[4] : 0;
            return ok;
        }
    }

    public partial class VamMcpBridge
    {
        //: THE SEAM. Production finds VPB's types among the loaded assemblies; a test points these at
        //: VPB-shaped fakes so the real reflection below runs against them.
        internal static Func<Type> VpbTagDatabaseTypeSource = FindVpbTagDatabaseType;
        internal static Func<Type> VpbHookTypeSource = FindVpbHookType;

        // NO PARAMETER, as with FindVpbLoaderType: the type name is a literal at the lookup, so no
        // wire input can choose what is resolved.
        static Type FindVpbTagDatabaseType()
        {
            try
            {
                Assembly[] asms = AppDomain.CurrentDomain.GetAssemblies();
                for (int i = 0; i < asms.Length; i++)
                {
                    Type t = null;
                    try { t = asms[i].GetType("VPB.VpbLocalDatabase", false); }
                    catch (Exception) { continue; }
                    if (t != null) return t;
                }
            }
            catch (Exception) { }
            return null;
        }

        static Type FindVpbHookType()
        {
            try
            {
                Assembly[] asms = AppDomain.CurrentDomain.GetAssemblies();
                for (int i = 0; i < asms.Length; i++)
                {
                    Type t = null;
                    try { t = asms[i].GetType("VPB.VamHookPlugin", false); }
                    catch (Exception) { continue; }
                    if (t != null) return t;
                }
            }
            catch (Exception) { }
            return null;
        }

        const BindingFlags VpbStatic = BindingFlags.Static | BindingFlags.Public | BindingFlags.NonPublic;

        /// <summary>Bind every member VPB's tag ops need. Never throws: what failed is in Missing.</summary>
        static VpbTagBinding BindVpbTags()
        {
            var b = new VpbTagBinding();
            Type db = null, hook = null;
            try { db = VpbTagDatabaseTypeSource(); } catch (Exception) { }
            try { hook = VpbHookTypeSource(); } catch (Exception) { }
            if (db == null) b.Missing.Add("VPB.VpbLocalDatabase");
            if (hook == null) b.Missing.Add("VPB.VamHookPlugin");

            if (db != null)
            {
                try
                {
                    b.ReadNames = db.GetMethod("TryReadAllGalleryUserTagNames", VpbStatic, null,
                        new[] { typeof(List<string>) }, null);
                    b.LoadCategory_ = db.GetMethod("TryLoadGalleryUserTagsForCategory", VpbStatic, null,
                        new[] { typeof(string), typeof(Dictionary<string, HashSet<string>>) }, null);
                    // The 4-argument STRING overload. VPB also has one taking its SQLite Connection
                    // first; binding by name alone could pick that one.
                    b.TagsForRow_ = db.GetMethod("TryGetGalleryUserTagsForRow", VpbStatic, null,
                        new[] { typeof(string), typeof(string), typeof(string), typeof(HashSet<string>) },
                        null);
                    Type[] write = new[] { typeof(string), typeof(string), typeof(string),
                        typeof(IEnumerable<string>), typeof(int).MakeByRefType() };
                    b.Assign_ = db.GetMethod("TryAssignGalleryUserTagsToRow", VpbStatic, null, write, null);
                    b.Remove_ = db.GetMethod("TryRemoveGalleryUserTagsFromRow", VpbStatic, null, write, null);
                    b.IsPseudo = db.GetMethod("IsGalleryAllVarPseudoCategory", VpbStatic, null,
                        new[] { typeof(string) }, null);
                }
                catch (Exception e) { b.Missing.Add("VPB.VpbLocalDatabase members: " + e.Message); }
                if (b.ReadNames == null) b.Missing.Add("TryReadAllGalleryUserTagNames");
                if (b.LoadCategory_ == null) b.Missing.Add("TryLoadGalleryUserTagsForCategory");
                if (b.TagsForRow_ == null) b.Missing.Add("TryGetGalleryUserTagsForRow");
                if (b.Assign_ == null) b.Missing.Add("TryAssignGalleryUserTagsToRow");
                if (b.Remove_ == null) b.Missing.Add("TryRemoveGalleryUserTagsFromRow");
                if (b.IsPseudo == null) b.Missing.Add("IsGalleryAllVarPseudoCategory");
            }
            if (hook != null)
            {
                try
                {
                    b.Singleton = hook.GetField("singleton", VpbStatic);
                    b.CategoryList = hook.GetField("m_GalleryCategories",
                        BindingFlags.Instance | BindingFlags.Public | BindingFlags.NonPublic);
                }
                catch (Exception e) { b.Missing.Add("VPB.VamHookPlugin members: " + e.Message); }
                if (b.Singleton == null) b.Missing.Add("VamHookPlugin.singleton");
                if (b.CategoryList == null) b.Missing.Add("VamHookPlugin.m_GalleryCategories");
            }
            return b;
        }

        // ---- the tag ops ------------------------------------------------------------------------

        internal const string VpbToolPrefix = "vam_adapter_vpb_";
        const int VpbMaxTagsPerCall = 8;
        const int VpbFindDefaultLimit = 25;
        const int VpbFindMaxLimit = 100;
        // VPB VamHookPlugin_Interface.cs: addCat("All", "var", "") -- the package-list tab.
        const string VpbPackageListCategory = "All";

        /// <summary>Dispatch a `vam_adapter_vpb_*` wire op, or null if the name is not one.</summary>
        JSONNode VpbTagDispatch(string tool, JSONNode args)
        {
            if (tool == null || !tool.StartsWith(VpbToolPrefix, StringComparison.Ordinal)) return null;
            string op = tool.Substring(VpbToolPrefix.Length);
            if (op != "list_tags" && op != "get_item_tags" && op != "find_tagged"
                && op != "add_item_tags" && op != "remove_item_tags"
                // VPB's tag CATEGORIES (VpbTagCategoryOps.cs).
                && op != "list_tag_categories" && op != "create_tag_category"
                && op != "set_tag_category" && op != "clear_tag_category"
                // Tag rename / delete / merge, category rename / recolour / delete.
                && op != "rename_tag" && op != "delete_tag" && op != "merge_tags"
                && op != "rename_tag_category" && op != "set_tag_category_color"
                && op != "delete_tag_category")
                return null;

            VpbTagBinding b = BindVpbTags();
            if (!b.Available)
            {
                var c = new JSONClass();
                var missing = new JSONArray();
                foreach (string m in b.Missing) missing.Add(m);
                c["missing"] = missing;
                return Err("precondition_failed",
                    "VPB's tag store is not available in this VaM (missing: "
                    + string.Join(", ", b.Missing.ToArray()) + ").", c);
            }
            try
            {
                switch (op)
                {
                    case "list_tags": return VpbListTags(b);
                    case "get_item_tags": return VpbItemTags(b, args);
                    case "find_tagged": return VpbFindTagged(b, args);
                    case "add_item_tags": return VpbWriteTags(b, args, true);
                    case "remove_item_tags": return VpbWriteTags(b, args, false);
                    default: return VpbTagCategoryDispatch(b, op, args);
                }
            }
            catch (InvalidOperationException e)
            {
                return Err("provider_error", e.Message);
            }
        }

        /// <summary>`Creator.Package.<version>:/path` -> (package, path). Refuses what these ops do
        /// not support: `.latest` (VPB keys concrete versions) and a loose path (no loose-path
        /// normalisation is bound).</summary>
        static bool TryParseVpbItem(string raw, out string pkg, out string path, out string why)
        {
            pkg = path = why = null;
            if (string.IsNullOrEmpty(raw)) { why = "'item' is required"; return false; }
            int sep = raw.IndexOf(":/", StringComparison.Ordinal);
            if (sep < 0)
            {
                why = "'item' must be a package address 'Creator.Package.<version>:/path'; loose files "
                    + "are not supported";
                return false;
            }
            pkg = raw.Substring(0, sep).Trim();
            path = raw.Substring(sep + 2).Replace('\\', '/').TrimStart('/');
            if (pkg.Length == 0 || path.Length == 0)
            {
                why = "'item' needs both a package and a path: 'Creator.Package.<version>:/path'";
                return false;
            }
            if (pkg.EndsWith(".latest", StringComparison.OrdinalIgnoreCase))
            {
                why = "'item' must name a concrete version; VPB keys tags by version. Resolve .latest "
                    + "with vam_find_content first";
                return false;
            }
            // A PACKAGE UID, exactly as VaM names one: Creator.Package.<digits>. Without this a
            // Windows path ("C:/Games/...") would split at its first ":/" and be accepted as
            // package "C" -- a row the gallery never shows, reported with knownToVaM=true because
            // the re-joined address is a real file. SELF: and versionless uids too.
            string[] parts = pkg.Split('.');
            bool shaped = parts.Length == 3 && pkg.IndexOfAny(new[] { ':', '/', '\\' }) < 0;
            if (shaped)
                foreach (string part in parts) if (part.Trim().Length == 0) shaped = false;
            if (shaped)
                foreach (char ch in parts[2]) if (ch < '0' || ch > '9') shaped = false;
            if (!shaped)
            {
                why = "'item' must start with a package uid 'Creator.Package.<version>' (a number), "
                    + "not '" + pkg + "'";
                return false;
            }
            return true;
        }

        static bool TrySplitVpbKey(string key, out string pkg, out string path)
        {
            pkg = path = null;
            int i = key == null ? -1 : key.IndexOf(VpbTagBinding.KeySeparator);
            if (i <= 0 || i == key.Length - 1) return false;
            pkg = key.Substring(0, i);
            path = key.Substring(i + 1);
            return true;
        }

        static JSONArray VpbStrings(IEnumerable<string> items)
        {
            var a = new JSONArray();
            foreach (string s in items) a.Add(s);
            return a;
        }

        static List<string> VpbSorted(IEnumerable<string> items)
        {
            var l = new List<string>(items);
            l.Sort(StringComparer.OrdinalIgnoreCase);
            return l;
        }

        /// <summary>1-8 tag names, trimmed, de-duplicated case-insensitively (VPB's own sets are
        /// OrdinalIgnoreCase), first spelling kept.</summary>
        static bool TryReadVpbTags(JSONNode node, out List<string> tags, out string why)
        {
            tags = new List<string>();
            why = null;
            var seen = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
            JSONArray arr = node != null ? node.AsArray : null;
            if (arr != null)
            {
                foreach (JSONNode n in arr)
                {
                    string t = n != null ? (n.Value ?? "").Trim() : "";
                    if (t.Length > 0 && seen.Add(t)) tags.Add(t);
                }
            }
            if (tags.Count < 1 || (arr != null && arr.Count > VpbMaxTagsPerCall))
            {
                why = "'tags' must hold 1 to " + VpbMaxTagsPerCall + " non-empty names";
                return false;
            }
            return true;
        }

        JSONNode VpbListTags(VpbTagBinding b)
        {
            List<string> cats = b.Categories();
            var items = new Dictionary<string, int>(StringComparer.OrdinalIgnoreCase);
            var byCat = new Dictionary<string, Dictionary<string, int>>(StringComparer.OrdinalIgnoreCase);
            var display = new Dictionary<string, string>(StringComparer.OrdinalIgnoreCase);
            int total = 0, unparsed = 0;
            foreach (string cat in cats)
            {
                foreach (var kv in b.LoadCategory(cat))
                {
                    string pkg, path;
                    if (!TrySplitVpbKey(kv.Key, out pkg, out path)) { unparsed++; continue; }
                    foreach (string tag in kv.Value)
                    {
                        total++;
                        if (!display.ContainsKey(tag)) display[tag] = tag;
                        int n;
                        items[tag] = items.TryGetValue(tag, out n) ? n + 1 : 1;
                        Dictionary<string, int> per;
                        if (!byCat.TryGetValue(tag, out per))
                            byCat[tag] = per = new Dictionary<string, int>(StringComparer.Ordinal);
                        per[cat] = per.TryGetValue(cat, out n) ? n + 1 : 1;
                    }
                }
            }
            foreach (string tag in b.Vocabulary())
                if (!display.ContainsKey(tag)) display[tag] = tag;

            var tags = new JSONArray();
            foreach (string tag in VpbSorted(display.Values))
            {
                var t = new JSONClass();
                t["name"] = tag;
                int n;
                t["items"].AsInt = items.TryGetValue(tag, out n) ? n : 0;
                var per = new JSONClass();
                Dictionary<string, int> counts;
                if (byCat.TryGetValue(tag, out counts))
                    foreach (var kv in counts) per[kv.Key].AsInt = kv.Value;
                t["byCategory"] = per;
                tags.Add(t);
            }
            var c = new JSONClass();
            c["tags"] = tags;
            c["totalAssignments"].AsInt = total;
            c["categories"] = VpbStrings(cats);
            c["unparsedRows"].AsInt = unparsed;
            return Ok(c);
        }

        JSONNode VpbItemTags(VpbTagBinding b, JSONNode args)
        {
            string pkg, path, why;
            if (!TryParseVpbItem(args["item"].Value, out pkg, out path, out why))
                return Err("bad_request", why);
            var tagged = new JSONArray();
            foreach (string cat in b.Categories())
            {
                HashSet<string> tags = b.TagsForRow(cat, pkg, path);
                if (tags.Count == 0) continue;
                var row = new JSONClass();
                row["category"] = cat;
                row["tags"] = VpbStrings(VpbSorted(tags));
                tagged.Add(row);
            }
            var c = new JSONClass();
            c["item"] = pkg + ":/" + path;
            c["package"] = pkg;
            c["path"] = path;
            c["tagged"] = tagged;
            return Ok(c);
        }

        /// <summary>The category must be one of VPB's live titles, EXACTLY: VPB stores whatever it is
        /// given, and a row under a near-miss title is one the gallery never shows.</summary>
        static bool TryVpbCategory(VpbTagBinding b, string raw, out string why)
        {
            why = null;
            List<string> cats = b.Categories();
            if (!string.IsNullOrEmpty(raw) && cats.Contains(raw)) return true;
            why = "'category' must be one of VPB's gallery categories, spelled exactly: "
                + string.Join(", ", cats.ToArray());
            return false;
        }

        JSONNode VpbFindTagged(VpbTagBinding b, JSONNode args)
        {
            List<string> wanted;
            string why;
            if (!TryReadVpbTags(args["tags"], out wanted, out why))
                return Err("bad_request", why);
            string match = args["match"].Value;
            if (string.IsNullOrEmpty(match)) match = "all";
            if (match != "all" && match != "any")
                return Err("bad_request", "'match' is 'all' or 'any'");
            string only = args["category"].Value;
            List<string> cats;
            if (!string.IsNullOrEmpty(only))
            {
                if (!TryVpbCategory(b, only, out why))
                    return Err("bad_request", why);
                cats = new List<string> { only };
            }
            else cats = b.Categories();

            int offset = Math.Max(0, args["offset"].AsInt);
            int limit = args["limit"].AsInt;
            if (limit <= 0) limit = VpbFindDefaultLimit;
            if (limit > VpbFindMaxLimit) limit = VpbFindMaxLimit;

            var hits = new List<string[]>();   // category, package, path
            var tagsOf = new Dictionary<string, HashSet<string>>(StringComparer.Ordinal);
            int unparsed = 0;
            foreach (string cat in cats)
            {
                foreach (var kv in b.LoadCategory(cat))
                {
                    string pkg, path;
                    if (!TrySplitVpbKey(kv.Key, out pkg, out path)) { unparsed++; continue; }
                    int have = 0;
                    foreach (string t in wanted) if (kv.Value.Contains(t)) have++;
                    if (match == "all" ? have != wanted.Count : have == 0) continue;
                    hits.Add(new[] { cat, pkg, path });
                    tagsOf[cat + "\n" + pkg + "\n" + path] = kv.Value;
                }
            }
            hits.Sort(delegate(string[] x, string[] y)
            {
                for (int i = 0; i < 3; i++)
                {
                    int d = string.Compare(x[i], y[i], StringComparison.OrdinalIgnoreCase);
                    if (d != 0) return d;
                }
                return 0;
            });

            var items = new JSONArray();
            for (int i = offset; i < hits.Count && i < offset + limit; i++)
            {
                string[] h = hits[i];
                var row = new JSONClass();
                row["category"] = h[0];
                row["item"] = h[1] + ":/" + h[2];
                row["package"] = h[1];
                row["path"] = h[2];
                row["tags"] = VpbStrings(VpbSorted(tagsOf[h[0] + "\n" + h[1] + "\n" + h[2]]));
                items.Add(row);
            }
            var c = new JSONClass();
            c["items"] = items;
            c["total"].AsInt = hits.Count;
            c["offset"].AsInt = offset;
            c["limit"].AsInt = limit;
            c["has_more"].AsBool = offset + limit < hits.Count;
            c["unparsedRows"].AsInt = unparsed;
            return Ok(c);
        }

        /// <summary>add_item_tags / remove_item_tags. `before` and `after` are BOTH read from VPB, and
        /// what was added or removed is their difference -- never VPB's return value, which says only
        /// that the transaction committed.</summary>
        JSONNode VpbWriteTags(VpbTagBinding b, JSONNode args, bool add)
        {
            string tool = VpbToolPrefix + (add ? "add_item_tags" : "remove_item_tags");
            string pkg, path, why;
            if (!TryParseVpbItem(args["item"].Value, out pkg, out path, out why))
                return Err("bad_request", why);
            string cat = args["category"].Value;
            if (!TryVpbCategory(b, cat, out why)) return Err("bad_request", why);
            // VPB's "All" tab lists whole .var packages and keys their rows to <pkg>:/meta.json, so
            // a tag on an ITEM filed there is stored but never shown (from VPB's source). Removing
            // stays allowed so such rows can be cleaned up.
            if (add && string.Equals(cat, VpbPackageListCategory, StringComparison.Ordinal))
                return Err("bad_request", "VPB's '" + VpbPackageListCategory + "' tab lists whole "
                    + "packages, not items, so a tag filed there would never be shown. Use the item's own "
                    + "tab (e.g. Scenes, Appearance), or EVERYTHING.");
            List<string> tags;
            if (!TryReadVpbTags(args["tags"], out tags, out why)) return Err("bad_request", why);

            HashSet<string> before = b.TagsForRow(cat, pkg, path);
            int n;
            bool ok = add ? b.Assign(cat, pkg, path, tags, out n) : b.Remove(cat, pkg, path, tags, out n);
            HashSet<string> after = b.TagsForRow(cat, pkg, path);

            var c = new JSONClass();
            c["item"] = pkg + ":/" + path;
            c["category"] = cat;
            c["before"] = VpbStrings(VpbSorted(before));
            c["after"] = VpbStrings(VpbSorted(after));
            bool known = false;
            try { known = MVR.FileManagement.FileManager.FileExists(pkg + ":/" + path, false, false); }
            catch (Exception) { }
            c["knownToVaM"].AsBool = known;
            if (!ok)
                return Err("provider_error",
                    "VPB reported failure (its SQLite store may be unavailable). 'before' and "
                    + "'after' show what it holds now.", c);

            // What CHANGED is reported in VPB's STORED spelling (it lowercases every name), taken
            // from the read-back sets -- not the caller's spelling, which would disagree with
            // `after`.
            var requested = new HashSet<string>(tags, StringComparer.OrdinalIgnoreCase);
            var changed = new List<string>();
            foreach (string stored in VpbSorted(add ? after : before))
            {
                if (!requested.Contains(stored)) continue;
                if (add ? !before.Contains(stored) : !after.Contains(stored)) changed.Add(stored);
            }
            var notDone = new JSONArray();
            foreach (string t in tags)
            {
                bool had = before.Contains(t), has = after.Contains(t);
                if (add ? (!had && has) : (had && !has)) continue;
                if (add ? has : !had)
                {
                    // Already there (add): nothing to do, and not listed. Never there (remove):
                    // nothing to do, and listed as not carried.
                    if (add) continue;
                    var r = new JSONClass();
                    r["tag"] = t;
                    r["reason"] = "the item did not carry it";
                    notDone.Add(r);
                    continue;
                }
                var miss = new JSONClass();
                miss["tag"] = t;
                miss["reason"] = add
                    ? "VPB committed but the item does not carry it: its per-item cap or its name rules"
                    : "VPB committed but the item still carries it";
                notDone.Add(miss);
            }
            c[add ? "added" : "removed"] = VpbStrings(changed);
            c[add ? "notApplied" : "notRemoved"] = notDone;
            return Ok(c);
        }

        /// <summary>ping's vpb.tags: whether the tag adapter can work in THIS process.</summary>
        static JSONClass VpbTagsReport()
        {
            var r = new JSONClass();
            VpbTagBinding b = BindVpbTags();
            r["available"].AsBool = b.Available;
            var missing = new JSONArray();
            foreach (string m in b.Missing) missing.Add(m);
            r["missing"] = missing;
            return r;
        }
    }
}
