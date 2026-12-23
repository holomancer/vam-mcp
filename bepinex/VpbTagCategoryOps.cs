// SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
//
// VPB's tag CATEGORIES -- named, colour-coded groups of the gallery's user tags -- and the tag-wide
// edits: rename, merge, delete.
//
// WHAT IS WRAPPED. VPB's own internal static calls on `VPB.VpbLocalDatabase` (VPB 0.31+, sources
// VpbLocalDatabase.GalleryUserTagCategories.cs and .GalleryUserTags.cs): category list, create,
// rename, recolour, delete, the BATCH assign (one transaction; a negative id clears) and the tag ->
// category read; and the tag rename (with its "tag ..." children, after a merge-conflict check the
// bridge computes; VPB's own preview runs only for a single target), merge and purge. VPB's SQLite
// file is never touched directly.
//
// BOUND SEPARATELY from the tag store (VpbTagOps.cs), so a VPB older than 0.31 keeps every tag op
// and answers these with precondition_failed naming the VPB it needs.
//
// VPB's LIST ARGUMENT. TryListGalleryUserTagCategories fills a List<> of VPB's own struct, and
// source_lint bans Activator.CreateInstance and GetConstructor. So the bridge closes its OWN
// generic factory (VpbNewList<T>, a plain `new List<T>()`, bound at compile time through a
// delegate) over the struct type taken from the bound method's parameter: no VPB code runs, and
// the struct's fields are read by literal name.
//
// THE GALLERY REFRESH. Each VPB GalleryPanel caches tag colours, invalidated only by its private
// AfterTagCategoryChange(), which VPB's own Tag Editor calls after every category write. After a
// write the bridge calls that same method on each gallery panel (VPB.Gallery.singleton's
// private `panels`, the list its public Panels property returns).
//
// Members copied from a Cecil probe of VPB.dll 0.32.688; tests/csharp/FakeVpb.cs mirrors them so
// the real reflection below runs in CI.
//
// Keep ASCII, Mono-2.0/.NET-3.5, C#5.
using System;
using System.Collections;
using System.Collections.Generic;
using System.Reflection;
using SimpleJSON;

namespace VamMcp
{
    /// <summary>VPB's tag-category calls, bound once. The reads throw when VPB throws or reports
    /// failure. A write never throws: it returns VPB's bool, or false with the reason in WriteError
    /// when VPB threw -- which it can do after its write landed, so the ops read back either way.</summary>
    internal sealed class VpbTagCategoryBinding
    {
        public bool Available { get { return Missing.Count == 0; } }
        public readonly List<string> Missing = new List<string>();
        /// <summary>The calls only SOME modes need (delete, rename, merge, recolour), by the VPB
        /// method name; each mode checks only its own, so a VPB without one keeps every other mode.</summary>
        public readonly HashSet<string> Absent = new HashSet<string>(StringComparer.Ordinal);
        public string VpbVersion = "";

        internal MethodInfo List_, Create_, AssignBatch_, ReadAssignments_, Delete_, NewRowList;
        internal MethodInfo Purge_, Merge_, PreviewRename_, RenameTag_, RenameCategory_, SetColor_;
        //: VPB's WHOLE item-link table (every category, loose rows too), read once.
        internal MethodInfo ReadAllLinks_, NewLinkList;
        internal FieldInfo LinkTag, LinkCategory, LinkPkg, LinkPath;
        internal FieldInfo RowId, RowName, RowColor;

        internal struct Row
        {
            public long Id;
            public string Name;
            public string Color;
        }

        static object Call(MethodInfo m, object[] args)
        {
            try { return m.Invoke(null, args); }
            catch (TargetInvocationException e)
            {
                throw new InvalidOperationException(
                    "VPB threw: " + (e.InnerException != null ? e.InnerException.Message : e.Message));
            }
        }

        static bool IsTrue(object o) { return o is bool && (bool)o; }

        /// <summary>Why the last write threw; null when it returned.</summary>
        public string WriteError { get; private set; }

        bool Write(MethodInfo m, object[] args)
        {
            WriteError = null;
            try { return IsTrue(Call(m, args)); }
            catch (InvalidOperationException e)
            {
                WriteError = e.Message;
                return false;
            }
        }

        /// <summary>Every category, in VPB's own order (name, case-insensitive).</summary>
        public List<Row> List()
        {
            object rows = Call(NewRowList, new object[0]);
            if (!IsTrue(Call(List_, new object[] { rows })))
                throw new InvalidOperationException("VPB could not list its tag categories");
            var outList = new List<Row>();
            foreach (object r in (IEnumerable)rows)
            {
                object id = RowId.GetValue(r);
                outList.Add(new Row
                {
                    Id = id is long ? (long)id : -1,
                    Name = RowName.GetValue(r) as string ?? "",
                    Color = RowColor.GetValue(r) as string ?? "",
                });
            }
            return outList;
        }

        public bool Create(string name, string color, out long id)
        {
            var args = new object[] { name, color, -1L };
            bool ok = Write(Create_, args);
            id = args[2] is long ? (long)args[2] : -1;
            return ok;
        }

        public bool AssignBatch(List<string> tags, long categoryId)
        {
            return Write(AssignBatch_, new object[] { tags, categoryId });
        }

        /// <summary>VPB clears the category from every tag that has it, then deletes the row.</summary>
        public bool Delete(long categoryId)
        {
            return Write(Delete_, new object[] { categoryId });
        }

        /// <summary>VPB deletes every item link of the tag and its row.</summary>
        public bool PurgeTag(string tag, out int linksRemoved)
        {
            var args = new object[] { tag, 0 };
            bool ok = Write(Purge_, args);
            linksRemoved = args[1] is int ? (int)args[1] : 0;
            return ok;
        }

        /// <summary>VPB copies every item link of the sources onto the target (created if missing), then
        /// deletes the sources.</summary>
        public bool MergeTags(List<string> sources, string into, out int linksMoved)
        {
            var args = new object[] { sources, into, "", 0 };
            bool ok = Write(Merge_, args);
            linksMoved = args[3] is int ? (int)args[3] : 0;
            return ok;
        }

        /// <summary>VPB's own check: would renaming the tag (and its children) land on a name that
        /// exists? false = VPB refuses the rename outright.</summary>
        public bool PreviewRename(string tag, string newName, out bool wouldMerge)
        {
            var args = new object[] { tag, newName, "", false };
            bool ok = IsTrue(Call(PreviewRename_, args));
            wouldMerge = args[3] is bool && (bool)args[3];
            return ok;
        }

        /// <summary>VPB renames the tag and its `tag + " " + rest` children.</summary>
        public bool RenameTag(string tag, string newName, out int linksMoved)
        {
            var args = new object[] { tag, newName, "", 0 };
            bool ok = Write(RenameTag_, args);
            linksMoved = args[3] is int ? (int)args[3] : 0;
            return ok;
        }

        /// <summary>Every item link VPB holds: {tag, gallery category, package uid, internal path}.
        /// A loose file's package uid is VPB's "__local__".</summary>
        public List<string[]> AllLinks()
        {
            object rows = Call(NewLinkList, new object[0]);
            if (!IsTrue(Call(ReadAllLinks_, new object[] { rows })))
                throw new InvalidOperationException("VPB could not read its tag assignments");
            var outList = new List<string[]>();
            foreach (object r in (IEnumerable)rows)
            {
                outList.Add(new[]
                {
                    LinkTag.GetValue(r) as string ?? "",
                    LinkCategory.GetValue(r) as string ?? "",
                    LinkPkg.GetValue(r) as string ?? "",
                    LinkPath.GetValue(r) as string ?? "",
                });
            }
            return outList;
        }

        public bool RenameCategory(long categoryId, string newName)
        {
            return Write(RenameCategory_, new object[] { categoryId, newName });
        }

        public bool SetCategoryColor(long categoryId, string color)
        {
            return Write(SetColor_, new object[] { categoryId, color });
        }

        /// <summary>Normalised tag name -> category id, for every tag that has one.</summary>
        public Dictionary<string, long> Assignments()
        {
            var map = new Dictionary<string, long>(StringComparer.OrdinalIgnoreCase);
            if (!IsTrue(Call(ReadAssignments_, new object[] { map })))
                throw new InvalidOperationException("VPB could not read its tag-category assignments");
            return map;
        }
    }

    public partial class VamMcpBridge
    {
        //: THE SEAM for the gallery refresh; the database type comes from VpbTagDatabaseTypeSource.
        internal static Func<Type> VpbGalleryTypeSource = FindVpbGalleryType;

        // NO PARAMETER, as with FindVpbTagDatabaseType: the type name is a literal at the lookup.
        static Type FindVpbGalleryType()
        {
            try
            {
                Assembly[] asms = AppDomain.CurrentDomain.GetAssemblies();
                for (int i = 0; i < asms.Length; i++)
                {
                    Type t = null;
                    try { t = asms[i].GetType("VPB.Gallery", false); }
                    catch (Exception) { continue; }
                    if (t != null) return t;
                }
            }
            catch (Exception) { }
            return null;
        }

        /// <summary>A plain new List of T: closed over VPB's row struct, so VPB's list call has the
        /// argument it declares without Activator (see the file header). Runs no VPB code.</summary>
        static List<T> VpbNewList<T>() { return new List<T>(); }

        /// <summary>Bind VPB's category calls. Never throws: what failed is in Missing.</summary>
        static VpbTagCategoryBinding BindVpbTagCategories()
        {
            var b = new VpbTagCategoryBinding();
            Type db = null;
            try { db = VpbTagDatabaseTypeSource(); } catch (Exception) { }
            if (db == null)
            {
                b.Missing.Add("VPB.VpbLocalDatabase");
                return b;
            }
            try { b.VpbVersion = db.Assembly.GetName().Version.ToString(); } catch (Exception) { }
            try
            {
                // Bound by name, then its ONE parameter checked: List<VPB's row struct>, whose
                // type the bridge cannot name at compile time.
                b.List_ = db.GetMethod("TryListGalleryUserTagCategories", VpbStatic);
                if (b.List_ != null)
                {
                    ParameterInfo[] ps = b.List_.GetParameters();
                    Type lt = ps.Length == 1 ? ps[0].ParameterType : null;
                    if (lt == null || !lt.IsGenericType || lt.GetGenericTypeDefinition() != typeof(List<>)
                        || b.List_.ReturnType != typeof(bool))
                        b.List_ = null;
                    else
                    {
                        Type row = lt.GetGenericArguments()[0];
                        b.RowId = row.GetField("Id");
                        b.RowName = row.GetField("Name");
                        b.RowColor = row.GetField("Color");
                        // The factory is bound at COMPILE time (a delegate), not looked up by name:
                        // only its type argument comes from VPB's metadata.
                        Func<List<int>> factory = VpbNewList<int>;
                        b.NewRowList = factory.Method.GetGenericMethodDefinition().MakeGenericMethod(row);
                    }
                }
                b.Create_ = db.GetMethod("TryCreateGalleryUserTagCategory", VpbStatic, null,
                    new[] { typeof(string), typeof(string), typeof(long).MakeByRefType() }, null);
                b.AssignBatch_ = db.GetMethod("TryAssignGalleryUserTagCategoryBatch", VpbStatic, null,
                    new[] { typeof(IEnumerable<string>), typeof(long) }, null);
                b.ReadAssignments_ = db.GetMethod("TryReadGalleryUserTagCategoryAssignments", VpbStatic,
                    null, new[] { typeof(Dictionary<string, long>) }, null);
                b.Delete_ = db.GetMethod("TryDeleteGalleryUserTagCategory", VpbStatic, null,
                    new[] { typeof(long) }, null);
                // Tag admin (GalleryUserTags.cs) and category rename / recolour.
                b.Purge_ = db.GetMethod("TryPurgeGalleryUserTagGlobally", VpbStatic, null,
                    new[] { typeof(string), typeof(int).MakeByRefType() }, null);
                b.Merge_ = db.GetMethod("TryMergeGalleryUserTagsInto", VpbStatic, null,
                    new[] { typeof(IEnumerable<string>), typeof(string), typeof(string).MakeByRefType(),
                        typeof(int).MakeByRefType() }, null);
                b.PreviewRename_ = db.GetMethod("TryPreviewGalleryUserTagRenameMergeConflict", VpbStatic, null,
                    new[] { typeof(string), typeof(string), typeof(string).MakeByRefType(),
                        typeof(bool).MakeByRefType() }, null);
                b.RenameTag_ = db.GetMethod("TryRenameGalleryUserTagPrefixWithChildren", VpbStatic, null,
                    new[] { typeof(string), typeof(string), typeof(string).MakeByRefType(),
                        typeof(int).MakeByRefType() }, null);
                b.RenameCategory_ = db.GetMethod("TryRenameGalleryUserTagCategory", VpbStatic, null,
                    new[] { typeof(long), typeof(string) }, null);
                b.SetColor_ = db.GetMethod("TrySetGalleryUserTagCategoryColor", VpbStatic, null,
                    new[] { typeof(long), typeof(string) }, null);
                // The whole link table, by name (its List<> holds VPB's own struct, built
                // with the same compile-time factory as the category list), its four fields by name.
                b.ReadAllLinks_ = db.GetMethod("TryReadAllGalleryUserTagAssignments", VpbStatic);
                if (b.ReadAllLinks_ != null)
                {
                    ParameterInfo[] ps = b.ReadAllLinks_.GetParameters();
                    Type lt = ps.Length == 1 ? ps[0].ParameterType : null;
                    if (lt == null || !lt.IsGenericType || lt.GetGenericTypeDefinition() != typeof(List<>)
                        || b.ReadAllLinks_.ReturnType != typeof(bool))
                        b.ReadAllLinks_ = null;
                    else
                    {
                        Type row = lt.GetGenericArguments()[0];
                        b.LinkTag = row.GetField("TagName");
                        b.LinkCategory = row.GetField("Category");
                        b.LinkPkg = row.GetField("PkgUid");
                        b.LinkPath = row.GetField("InternalPath");
                        Func<List<int>> factory = VpbNewList<int>;
                        b.NewLinkList = factory.Method.GetGenericMethodDefinition().MakeGenericMethod(row);
                        foreach (FieldInfo f in new[] { b.LinkTag, b.LinkCategory, b.LinkPkg, b.LinkPath })
                            if (f == null || f.FieldType != typeof(string)) b.ReadAllLinks_ = null;
                    }
                }
            }
            catch (Exception e) { b.Missing.Add("VPB.VpbLocalDatabase category members: " + e.Message); }
            if (b.List_ == null) b.Missing.Add("TryListGalleryUserTagCategories");
            // Every field's TYPE too: a retyped Name or Color would otherwise read as "" for every
            // category (`as string`), a silent wrong answer instead of a refusal.
            else if (b.RowId == null || b.RowName == null || b.RowColor == null
                || b.RowId.FieldType != typeof(long) || b.RowName.FieldType != typeof(string)
                || b.RowColor.FieldType != typeof(string))
                b.Missing.Add("GalleryUserTagCategoryInfo.Id/Name/Color (long, string, string)");
            if (b.Create_ == null) b.Missing.Add("TryCreateGalleryUserTagCategory");
            if (b.AssignBatch_ == null) b.Missing.Add("TryAssignGalleryUserTagCategoryBatch");
            if (b.ReadAssignments_ == null) b.Missing.Add("TryReadGalleryUserTagCategoryAssignments");
            if (b.Delete_ == null) b.Absent.Add("TryDeleteGalleryUserTagCategory");
            if (b.Purge_ == null) b.Absent.Add("TryPurgeGalleryUserTagGlobally");
            if (b.Merge_ == null) b.Absent.Add("TryMergeGalleryUserTagsInto");
            if (b.PreviewRename_ == null) b.Absent.Add("TryPreviewGalleryUserTagRenameMergeConflict");
            if (b.RenameTag_ == null) b.Absent.Add("TryRenameGalleryUserTagPrefixWithChildren");
            if (b.RenameCategory_ == null) b.Absent.Add("TryRenameGalleryUserTagCategory");
            if (b.SetColor_ == null) b.Absent.Add("TrySetGalleryUserTagCategoryColor");
            if (b.ReadAllLinks_ == null) b.Absent.Add("TryReadAllGalleryUserTagAssignments");
            return b;
        }

        /// <summary>The optional VPB calls each mode needs (beyond the category core).</summary>
        static string[] VpbCallsFor(string op)
        {
            switch (op)
            {
                case "delete_tag_category": return new[] { "TryDeleteGalleryUserTagCategory" };
                case "delete_tag":
                    return new[] { "TryPurgeGalleryUserTagGlobally", "TryReadAllGalleryUserTagAssignments" };
                case "merge_tags":
                    return new[] { "TryMergeGalleryUserTagsInto", "TryReadAllGalleryUserTagAssignments" };
                case "rename_tag":
                    return new[] { "TryPreviewGalleryUserTagRenameMergeConflict",
                        "TryRenameGalleryUserTagPrefixWithChildren", "TryReadAllGalleryUserTagAssignments" };
                case "rename_tag_category": return new[] { "TryRenameGalleryUserTagCategory" };
                case "set_tag_category_color": return new[] { "TrySetGalleryUserTagCategoryColor" };
                default: return new string[0];
            }
        }

        // ---- the ops ----------------------------------------------------------------------------

        const int VpbCategoryNameMax = 64;   // VPB's GalleryUserTagCategoryNameMaxLength
        // VPB's own new-category colour: GalleryPanel.TagCategoryDefaultNewColor (0.30, 0.42, 0.55)
        // written by its ColorToHexRgb (Mathf.RoundToInt of 76.5, 107.1, 140.25).
        const string VpbDefaultCategoryColor = "#4C6B8C";
        const int VpbCategoryNamesShown = 30;

        /// <summary>The category ops, after the tag store bound (VpbTagDispatch).</summary>
        JSONNode VpbTagCategoryDispatch(VpbTagBinding tags, string op, JSONNode args)
        {
            VpbTagCategoryBinding cb = BindVpbTagCategories();
            if (!cb.Available)
            {
                var c = new JSONClass();
                c["missing"] = VpbStrings(cb.Missing);
                c["vpbVersion"] = cb.VpbVersion;
                return Err("precondition_failed",
                    "VPB's tag categories need VPB 0.31 or newer"
                    + (cb.VpbVersion.Length > 0 ? " (this VaM has VPB " + cb.VpbVersion + ")" : "")
                    + "; missing: " + string.Join(", ", cb.Missing.ToArray()) + ". The tag modes still work.", c);
            }
            var absent = new List<string>();
            foreach (string call in VpbCallsFor(op)) if (cb.Absent.Contains(call)) absent.Add(call);
            if (absent.Count > 0)
            {
                var m = new JSONClass();
                m["missing"] = VpbStrings(absent);
                m["vpbVersion"] = cb.VpbVersion;
                return Err("precondition_failed", "this VPB"
                    + (cb.VpbVersion.Length > 0 ? " (" + cb.VpbVersion + ")" : "")
                    + " lacks what this mode needs (missing: " + string.Join(", ", absent.ToArray())
                    + "). The other modes still work; VPB's Tag Editor can do it by hand.", m);
            }
            switch (op)
            {
                case "list_tag_categories": return VpbListTagCategories(tags, cb);
                case "create_tag_category": return VpbCreateTagCategory(cb, args);
                case "set_tag_category": return VpbSetTagCategory(tags, cb, args, true);
                case "clear_tag_category": return VpbSetTagCategory(tags, cb, args, false);
                case "rename_tag_category": return VpbRenameTagCategory(cb, args);
                case "set_tag_category_color": return VpbSetTagCategoryColor(cb, args);
                case "rename_tag": return VpbRenameTag(tags, cb, args);
                case "delete_tag": return VpbDeleteTag(tags, cb, args);
                case "merge_tags": return VpbMergeTags(tags, cb, args);
                default: return VpbDeleteTagCategory(cb, args);
            }
        }

        /// <summary>VPB's own delete -- it clears the category from every tag that has it, then
        /// deletes the row. The category and its tags are read BEFORE (so the reply says what to
        /// rebuild), and the absence of both is read back AFTER, never taken from VPB's bool. The
        /// delete tool is client-gated: the user's MCP client prompts on that tool's own name.</summary>
        JSONNode VpbDeleteTagCategory(VpbTagCategoryBinding cb, JSONNode args)
        {
            string name = args["tagCategory"] != null ? (args["tagCategory"].Value ?? "").Trim() : "";
            List<VpbTagCategoryBinding.Row> cats = cb.List();
            VpbTagCategoryBinding.Row target;
            if (!VpbFindCategoryByName(cats, name, out target))
                return Err("bad_request", "'tagCategory' must name an existing VPB tag category, spelled "
                    + "exactly (case too): " + VpbCategoryNames(cats) + ".");
            if (target.Id < 0)
                return Err("provider_error", "VPB lists the category '" + target.Name + "' with id "
                    + target.Id + "; VPB's delete ignores a negative id, so nothing was deleted.");

            Dictionary<string, long> before = cb.Assignments();
            var members = new List<string>();
            foreach (var kv in before) if (kv.Value == target.Id) members.Add(kv.Key);
            var c = new JSONClass();
            c["deleted"] = VpbCategoryJson(target);
            c["tagsCleared"] = VpbStrings(VpbSorted(members));
            c["rebuild"] = "to undo: create_tag_category with this name and colour (VPB gives it a new id), "
                + "then set_tag_category with tagsCleared";

            bool ok = cb.Delete(target.Id);
            string failure = cb.WriteError;
            List<VpbTagCategoryBinding.Row> after;
            Dictionary<string, long> assigned;
            try
            {
                after = cb.List();
                assigned = cb.Assignments();
            }
            catch (InvalidOperationException e)
            {
                c["gallery"] = VpbRefreshGallery();
                return Err("provider_error", (ok ? "VPB reported the category deleted" : VpbFailure(failure))
                    + ", but reading it back failed (" + e.Message + "). " + VpbMayHaveLanded, c);
            }
            VpbTagCategoryBinding.Row still;
            bool stillListed = VpbFindCategory(after, target.Id, out still);
            var notCleared = new List<string>();
            foreach (var kv in assigned) if (kv.Value == target.Id) notCleared.Add(kv.Key);
            c["stillListed"].AsBool = stillListed;
            c["notCleared"] = VpbStrings(VpbSorted(notCleared));
            if (!ok)
                return VpbWriteFailed(failure, "'stillListed' and 'notCleared' show what it holds now.", null, c);
            c["gallery"] = VpbRefreshGallery();
            if (stillListed)
                return Err("provider_error", "VPB reported the category deleted, but it is still listed "
                    + "on read-back.", c);
            c["complete"].AsBool = notCleared.Count == 0;
            return Ok(c);
        }

        /// <summary>A SQLite id as a JSON number. VPB's ids count up from 1 and it keeps at most 512
        /// categories, so an id past int range is not expected; it is then sent as its digits.</summary>
        static void VpbPutId(JSONClass c, string key, long id)
        {
            if (id >= int.MinValue && id <= int.MaxValue) c[key].AsInt = (int)id;
            else c[key] = id.ToString(System.Globalization.CultureInfo.InvariantCulture);
        }

        static JSONClass VpbCategoryJson(VpbTagCategoryBinding.Row row)
        {
            var c = new JSONClass();
            VpbPutId(c, "id", row.Id);
            c["name"] = row.Name;
            c["color"] = row.Color;
            return c;
        }

        static string VpbCategoryNames(List<VpbTagCategoryBinding.Row> cats)
        {
            if (cats.Count == 0) return "(none yet)";
            var names = new List<string>();
            for (int i = 0; i < cats.Count && i < VpbCategoryNamesShown; i++) names.Add("'" + cats[i].Name + "'");
            string s = string.Join(", ", names.ToArray());
            if (cats.Count > VpbCategoryNamesShown) s += " and " + (cats.Count - VpbCategoryNamesShown) + " more";
            return s;
        }

        JSONNode VpbListTagCategories(VpbTagBinding tags, VpbTagCategoryBinding cb)
        {
            List<VpbTagCategoryBinding.Row> cats = cb.List();
            Dictionary<string, long> assigned = cb.Assignments();
            var members = new Dictionary<long, List<string>>();
            foreach (var row in cats) if (!members.ContainsKey(row.Id)) members[row.Id] = new List<string>();
            var dangling = new JSONArray();
            foreach (string tag in VpbSorted(assigned.Keys))
            {
                long id = assigned[tag];
                List<string> into;
                if (members.TryGetValue(id, out into)) { into.Add(tag); continue; }
                var d = new JSONClass();
                d["tag"] = tag;
                VpbPutId(d, "categoryId", id);
                dangling.Add(d);
            }
            var uncategorized = new SortedDictionary<string, string>(StringComparer.OrdinalIgnoreCase);
            foreach (string tag in tags.Vocabulary())
                if (!assigned.ContainsKey(tag) && !uncategorized.ContainsKey(tag)) uncategorized[tag] = tag;

            var list = new JSONArray();
            foreach (var row in cats)
            {
                JSONClass c = VpbCategoryJson(row);
                c["tags"] = VpbStrings(VpbSorted(members[row.Id]));
                list.Add(c);
            }
            var outc = new JSONClass();
            outc["tagCategories"] = list;
            outc["uncategorized"] = VpbStrings(uncategorized.Values);
            outc["danglingTags"] = dangling;
            outc["means"] = "each VPB tag category (id, name, colour) with the tags in it; uncategorized: "
                + "tags in none; danglingTags: tags whose category id names no category";
            return Ok(outc);
        }

        /// <summary>VPB's own name rule (NormalizeGalleryUserTagCategoryName), checked first so a
        /// refusal says WHY instead of VPB's bare false.</summary>
        static bool TryVpbCategoryName(JSONNode node, out string name, out string why)
        {
            return TryVpbCategoryName(node, "'tagCategory'", out name, out why);
        }

        static bool TryVpbCategoryName(JSONNode node, string label, out string name, out string why)
        {
            why = null;
            name = node != null ? (node.Value ?? "").Trim() : "";
            if (name.Length == 0)
            {
                why = label + " is required: a category name of 1 to " + VpbCategoryNameMax + " characters";
                return false;
            }
            if (name.Length > VpbCategoryNameMax)
            {
                why = label + " is " + name.Length + " characters; VPB allows at most " + VpbCategoryNameMax;
                return false;
            }
            foreach (char ch in name)
            {
                if (ch != '\t' && char.IsControl(ch))
                {
                    why = label + " may not hold a line break or a control character";
                    return false;
                }
            }
            return true;
        }

        const int VpbTagNameMax = 512;   // VPB's GalleryUserTagNameMaxLength

        /// <summary>VPB's own tag-name rule (NormalizeGalleryUserTagName: trim, lowercase, 1-512, no
        /// line break or control character but tab), checked first so a refusal says why.</summary>
        static bool TryVpbTagName(JSONNode node, string label, out string norm, out string why)
        {
            why = null;
            norm = node != null ? (node.Value ?? "").Trim().ToLowerInvariant() : "";
            if (norm.Length == 0) { why = label + " is required: a tag name"; return false; }
            if (norm.Length > VpbTagNameMax)
            {
                why = label + " is " + norm.Length + " characters; VPB allows at most " + VpbTagNameMax;
                return false;
            }
            foreach (char ch in norm)
            {
                if (ch != '\t' && char.IsControl(ch))
                {
                    why = label + " may not hold a line break or a control character";
                    return false;
                }
            }
            return true;
        }

        static bool IsVpbHexColor(string s)
        {
            if (s == null || s.Length != 7 || s[0] != '#') return false;
            for (int i = 1; i < 7; i++)
            {
                char ch = s[i];
                bool hex = (ch >= '0' && ch <= '9') || (ch >= 'a' && ch <= 'f') || (ch >= 'A' && ch <= 'F');
                if (!hex) return false;
            }
            return true;
        }

        /// <summary>A category from VPB, by its id, as read back.</summary>
        static bool VpbFindCategory(List<VpbTagCategoryBinding.Row> cats, long id, out VpbTagCategoryBinding.Row row)
        {
            foreach (var r in cats) if (r.Id == id) { row = r; return true; }
            row = new VpbTagCategoryBinding.Row();
            return false;
        }

        /// <summary>A category by its name, EXACTLY (case included, as VPB stores and keys it) --
        /// the one lookup set_tag_category, rename_tag_category, set_tag_category_color and
        /// delete_tag_category all use.</summary>
        static bool VpbFindCategoryByName(List<VpbTagCategoryBinding.Row> cats, string name,
            out VpbTagCategoryBinding.Row row)
        {
            foreach (var r in cats)
                if (string.Equals(r.Name, name, StringComparison.Ordinal)) { row = r; return true; }
            row = new VpbTagCategoryBinding.Row();
            return false;
        }

        JSONNode VpbCreateTagCategory(VpbTagCategoryBinding cb, JSONNode args)
        {
            string name, why;
            if (!TryVpbCategoryName(args["tagCategory"], out name, out why)) return Err("bad_request", why);
            string requested = args["color"] != null ? (args["color"].Value ?? "").Trim() : "";
            if (requested.Length > 0 && !IsVpbHexColor(requested))
                return Err("bad_request", "'color' must be #RRGGBB (e.g. #4C6B8C), not '" + requested + "'");
            string color = requested.Length > 0 ? requested : VpbDefaultCategoryColor;

            List<VpbTagCategoryBinding.Row> before = cb.List();
            foreach (var row in before)
            {
                if (string.Equals(row.Name, name, StringComparison.Ordinal))
                {
                    // Nothing to write: VPB's create would return this id and keep its colour.
                    var same = new JSONClass();
                    same["created"].AsBool = false;
                    same["tagCategory"] = VpbCategoryJson(row);
                    same["categoriesBefore"].AsInt = before.Count;
                    same["categoriesAfter"].AsInt = before.Count;
                    if (requested.Length > 0 && !string.Equals(requested, row.Color, StringComparison.OrdinalIgnoreCase))
                    {
                        same["colorNotApplied"] = requested;
                        same["note"] = "the category already exists; its colour is unchanged (mode "
                            + "set_tag_category_color changes it)";
                    }
                    return Ok(same);
                }
            }
            foreach (var row in before)
            {
                if (string.Equals(row.Name, name, StringComparison.OrdinalIgnoreCase))
                    return Err("bad_request", "a tag category '" + row.Name + "' already exists; VPB would "
                        + "store '" + name + "' as a second, near-identical one (names keep their case). "
                        + "Use '" + row.Name + "'.");
            }

            var beforeIds = new HashSet<long>();
            foreach (var row in before) beforeIds.Add(row.Id);

            long id;
            bool ok = cb.Create(name, color, out id);
            string failure = cb.WriteError;
            var c = new JSONClass();
            c["categoriesBefore"].AsInt = before.Count;
            List<VpbTagCategoryBinding.Row> after;
            try { after = cb.List(); }
            catch (InvalidOperationException e)
            {
                if (!ok && failure == null) return Err("provider_error", VpbCreateRefused, c);
                // VPB said it committed, or threw: the write may well be there. Refresh as VPB's own
                // editor would, and say where to look.
                c["gallery"] = VpbRefreshGallery();
                return Err("provider_error", (ok ? "VPB reported the category created" : VpbFailure(failure))
                    + ", but reading it back failed (" + e.Message + "). " + VpbMayHaveLanded, c);
            }
            c["categoriesAfter"].AsInt = after.Count;
            VpbTagCategoryBinding.Row made;
            // A write that threw returned no id: look for the name, which no category had before.
            if (failure != null)
            {
                if (!VpbFindCategoryByName(after, name, out made))
                    return VpbWriteFailed(failure, "No category of that name is listed now.", null, c);
                id = made.Id;
            }
            if (id < 0 || !VpbFindCategory(after, id, out made))
            {
                if (!ok && failure == null) return Err("provider_error", VpbCreateRefused, c);
                c["gallery"] = VpbRefreshGallery();
                return Err("provider_error", (id < 0
                        ? "VPB reported the category created but returned no id"
                        : "VPB reported category id " + id + " created, but no category with that id was read back")
                    + ". " + VpbMayHaveLanded, c);
            }
            // `created` is what the READ-BACK shows -- a category whose id was not there before --
            // never VPB's bool.
            c["created"].AsBool = !beforeIds.Contains(made.Id);
            c["tagCategory"] = VpbCategoryJson(made);
            c["gallery"] = VpbRefreshGallery();
            if (!string.Equals(made.Name, name, StringComparison.Ordinal))
                return Err("provider_error", "VPB answered with category id " + made.Id + ", which reads "
                    + "back as '" + made.Name + "', not '" + name + "'. " + VpbMayHaveLanded, c);
            if (!ok) c["note"] = VpbFailure(failure) + ", but the category reads back as created";
            return Ok(c);
        }

        static string VpbFailure(string failure)
        {
            return failure == null ? "VPB reported failure" : "the write failed (" + failure + ")";
        }

        /// <summary>The answer to a write VPB said failed (`failure` null) or that threw. `c` holds the
        /// read-back, and `shows` says which of its fields tell what VPB has now. A write that threw may
        /// have landed, so VPB's gallery is refreshed for it as after one that worked.</summary>
        static JSONNode VpbWriteFailed(string failure, string shows, ICollection<string> gone, JSONClass c)
        {
            if (failure != null) c["gallery"] = VpbRefreshGallery(gone);
            return Err("provider_error", (failure == null
                    ? "VPB reported failure (its SQLite store may be unavailable)."
                    : VpbFailure(failure) + "; it may still have landed.")
                + (shows.Length > 0 ? " " + shows : ""), c);
        }

        const string VpbCreateRefused = "VPB did not create the category: its store may be unavailable, "
            + "or it already holds VPB's maximum of 512 categories.";
        // Names the mode, not the tool.
        const string VpbMayHaveLanded = "The write may have landed: read mode list_tag_categories (or list_tags) "
            + "to check.";

        /// <summary>set_tag_category / clear_tag_category. `before` and `after` are BOTH read from
        /// VPB; what changed is their difference, never VPB's return value.</summary>
        JSONNode VpbSetTagCategory(VpbTagBinding tagStore, VpbTagCategoryBinding cb, JSONNode args, bool set)
        {
            List<string> asked;
            string why;
            if (!TryReadVpbTags(args["tags"], out asked, out why)) return Err("bad_request", why);

            List<VpbTagCategoryBinding.Row> cats = cb.List();
            var target = new VpbTagCategoryBinding.Row { Id = -1 };
            if (set)
            {
                string name = args["tagCategory"] != null ? (args["tagCategory"].Value ?? "").Trim() : "";
                if (!VpbFindCategoryByName(cats, name, out target))
                    return Err("bad_request", "'tagCategory' must name an existing VPB tag category, spelled "
                        + "exactly (case too): " + VpbCategoryNames(cats) + ". Create one first.");
                // VPB CLEARS on a negative id, so set must never pass one.
                if (target.Id < 0)
                    return Err("provider_error", "VPB lists the category '" + target.Name + "' with id "
                        + target.Id + "; VPB would read that as 'clear', so nothing was written.");
            }

            // VPB's batch assign CREATES a tag that does not exist. Refuse instead: this never adds
            // a name to the user's tag list (that is what tagging an item does). ORDINAL, as VPB's
            // own lookup is (`name=?` after lowercasing): a stored name that is not lowercase does
            // not match it, and VPB would create a lowercase twin.
            var vocabulary = new HashSet<string>(tagStore.Vocabulary(), StringComparer.Ordinal);
            var tags = new List<string>();
            var unknown = new List<string>();
            foreach (string t in asked)
            {
                string norm = t.Trim().ToLowerInvariant();   // VPB's NormalizeGalleryUserTagName
                if (vocabulary.Contains(norm)) tags.Add(norm);
                else unknown.Add(t);
            }
            if (unknown.Count > 0)
                return Err("bad_request", "not in VPB's tag list: " + string.Join(", ", unknown.ToArray())
                    + ". A category is set only on existing tags (nothing was written); tag an item to add a name.");

            Dictionary<string, long> before = cb.Assignments();
            bool ok = cb.AssignBatch(tags, set ? target.Id : -1);
            string failure = cb.WriteError;
            Dictionary<string, long> after;
            List<VpbTagCategoryBinding.Row> catsAfter;
            try
            {
                after = cb.Assignments();
                catsAfter = cb.List();
            }
            catch (InvalidOperationException e)
            {
                // The write may be there even though it cannot be seen: refresh as VPB's own
                // editor would, and say where to look.
                var lost = new JSONClass();
                if (set) lost["tagCategory"] = VpbCategoryJson(target);
                lost["requested"] = VpbStrings(VpbSorted(tags));
                lost["gallery"] = VpbRefreshGallery();
                return Err("provider_error", (ok ? "VPB reported the write committed" : VpbFailure(failure))
                    + ", but reading the tags' categories back failed (" + e.Message + "). "
                    + VpbMayHaveLanded, lost);
            }

            var rows = new JSONArray();
            var changed = new List<string>();
            var notApplied = new JSONArray();
            foreach (string t in VpbSorted(tags))
            {
                long b, a;
                bool had = before.TryGetValue(t, out b), has = after.TryGetValue(t, out a);
                var r = new JSONClass();
                r["tag"] = t;
                r["before"] = had ? VpbCategoryLabel(catsAfter, cats, b) : "";
                r["after"] = has ? VpbCategoryLabel(catsAfter, cats, a) : "";
                rows.Add(r);
                if (had != has || (had && a != b)) changed.Add(t);
                bool reached = set ? (has && a == target.Id) : !has;
                if (!reached)
                {
                    var miss = new JSONClass();
                    miss["tag"] = t;
                    miss["reason"] = set
                        ? "VPB committed but the tag is not in the category on read-back"
                        : "VPB committed but the tag still has a category on read-back";
                    notApplied.Add(miss);
                }
            }
            var c = new JSONClass();
            if (set) c["tagCategory"] = VpbCategoryJson(target);
            c["tags"] = rows;
            c["changed"] = VpbStrings(changed);
            c["notApplied"] = notApplied;
            c["complete"].AsBool = notApplied.Count == 0;
            c["means"] = "before/after: each tag's category as read from VPB before and after the write; '' = none";
            if (!ok)
                return VpbWriteFailed(failure, "'tags' shows what it holds now.", null, c);
            c["gallery"] = VpbRefreshGallery();
            return Ok(c);
        }

        static string VpbCategoryLabel(List<VpbTagCategoryBinding.Row> now, List<VpbTagCategoryBinding.Row> then, long id)
        {
            VpbTagCategoryBinding.Row row;
            if (VpbFindCategory(now, id, out row) || VpbFindCategory(then, id, out row)) return row.Name;
            return "(category id " + id + ")";
        }

        // ---- tag rename / delete / merge, category rename / recolour -------------------------------

        //: How many {category, item} rows one reply lists, all tags together; the totals
        //: say how many more there were.
        const int VpbRebuildItemCap = 200;
        //: VPB's package uid for a loose file (GalleryUserTagLoosePkgUid).
        const string VpbLoosePkgUid = "__local__";

        /// <summary>Tag name -> every item link of it, as {gallery category, package uid, path}, from
        /// VPB's WHOLE link table read once: categories that are not a live gallery
        /// tab (VPB's "ALL VAR", an old title) and loose files included, so nothing is missed.</summary>
        static Dictionary<string, List<string[]>> VpbItemsOf(VpbTagCategoryBinding cb, ICollection<string> tags)
        {
            var found = new Dictionary<string, List<string[]>>(StringComparer.OrdinalIgnoreCase);
            foreach (string t in tags) found[t] = new List<string[]>();
            foreach (string[] link in cb.AllLinks())
            {
                List<string[]> list;
                if (found.TryGetValue(link[0], out list)) list.Add(new[] { link[1], link[2], link[3] });
            }
            foreach (var list in found.Values)
                list.Sort(delegate(string[] x, string[] y)
                {
                    for (int i = 0; i < 3; i++)
                    {
                        int d = string.Compare(x[i], y[i], StringComparison.OrdinalIgnoreCase);
                        if (d != 0) return d;
                    }
                    return 0;
                });
            return found;
        }

        static string VpbLinkKey(string[] it) { return it[0] + "\n" + it[1] + "\n" + it[2]; }

        /// <summary>{category, item} rows, at most what is left of the reply's budget; the totals go on
        /// `into` as itemsTotal / itemsOmitted / itemsNotRestorable. A row add_tags could not put back
        /// (a loose file, or a category it does not offer) carries a `note` saying why.</summary>
        static void VpbPutItems(JSONClass into, List<string[]> items, HashSet<string> addable, ref int budget)
        {
            var arr = new JSONArray();
            int shown = 0, notRestorable = 0;
            foreach (string[] it in items)
            {
                bool loose = string.Equals(it[1], VpbLoosePkgUid, StringComparison.Ordinal);
                string note = loose ? "a loose file: add_tags takes package items only"
                    : !addable.Contains(it[0]) ? "a category add_tags does not offer (not a gallery tab items are filed in)"
                    : null;
                if (note != null) notRestorable++;
                if (budget <= 0) continue;
                var row = new JSONClass();
                row["category"] = it[0];
                row["item"] = loose ? it[2] : it[1] + ":/" + it[2];
                if (note != null) row["note"] = note;
                arr.Add(row);
                shown++;
                budget--;
            }
            into["items"] = arr;
            into["itemsTotal"].AsInt = items.Count;
            into["itemsOmitted"].AsInt = items.Count - shown;
            into["itemsNotRestorable"].AsInt = notRestorable;
        }

        /// <summary>The gallery categories add_tags accepts: VPB's live tabs, minus "All" (it lists
        /// packages, so add_tags refuses it).</summary>
        static HashSet<string> VpbAddableCategories(VpbTagBinding b)
        {
            var set = new HashSet<string>(b.Categories(), StringComparer.Ordinal);
            set.Remove(VpbPackageListCategory);
            return set;
        }

        static HashSet<string> VpbVocabulary(VpbTagBinding b)
        {
            return new HashSet<string>(b.Vocabulary(), StringComparer.Ordinal);
        }

        /// <summary>The tag's category as {id, name, colour}, or null.</summary>
        static JSONClass VpbTagCategoryOf(Dictionary<string, long> assigned, List<VpbTagCategoryBinding.Row> cats,
            string tag)
        {
            long id;
            VpbTagCategoryBinding.Row row;
            if (!assigned.TryGetValue(tag, out id) || !VpbFindCategory(cats, id, out row)) return null;
            return VpbCategoryJson(row);
        }

        /// <summary>rename_tag: VPB's prefix-with-children rename. Refused when it would MERGE into an
        /// existing tag (that is merge_tags, irreversible) or when renaming back would also catch a tag
        /// that is not one of the renamed ones (so it would not undo it). VPB moves each renamed tag to a
        /// new row, which drops its category; each one is put back in its old category with VPB's batch
        /// assign, so renaming back undoes it. A VPB write that throws is not read back: the dispatcher
        /// answers provider_error, and the tag may already be renamed.</summary>
        JSONNode VpbRenameTag(VpbTagBinding ts, VpbTagCategoryBinding cb, JSONNode args)
        {
            string tag, newName, why;
            if (!TryVpbTagName(args["tag"], "'tag'", out tag, out why)) return Err("bad_request", why);
            if (!TryVpbTagName(args["newName"], "'newName'", out newName, out why)) return Err("bad_request", why);
            if (string.Equals(tag, newName, StringComparison.Ordinal))
                return Err("bad_request", "'newName' is the tag's own name (tag names are lowercase)");
            HashSet<string> vocab = VpbVocabulary(ts);
            if (!vocab.Contains(tag))
                return Err("bad_request", "not in VPB's tag list: " + tag + ". Nothing was renamed.");

            // The tags VPB will rename, by VPB's own rule (the tag and its "tag ..." children).
            var pairs = new List<string[]>();
            foreach (string v in VpbSorted(vocab))
            {
                if (string.Equals(v, tag, StringComparison.OrdinalIgnoreCase)) pairs.Add(new[] { v, newName });
                else if (v.Length > tag.Length && v.StartsWith(tag, StringComparison.OrdinalIgnoreCase)
                    && v[tag.Length] == ' ')
                    pairs.Add(new[] { v, newName + v.Substring(tag.Length) });
            }
            // The merge check is computed HERE, from VPB's own targets against its tag list: VPB
            // 0.32.688's preview resets its statement only on a hit, so it fails for any tag whose
            // first target is free and that has a child. VPB's preview still runs when there is
            // exactly one target, where it works.
            var tos = new HashSet<string>(StringComparer.Ordinal);
            var collisions = new List<string>();
            foreach (string[] p in pairs)
            {
                if (p[1].Length > VpbTagNameMax)
                    return Err("bad_request", "renaming '" + p[0] + "' would make '" + p[1].Substring(0, 40)
                        + "...' longer than " + VpbTagNameMax + " characters. Nothing was renamed.");
                tos.Add(p[1]);
                if (vocab.Contains(p[1]) && !string.Equals(p[1], p[0], StringComparison.Ordinal)) collisions.Add(p[1]);
            }
            if (pairs.Count == 1 && collisions.Count == 0)
            {
                bool vpbSaysMerge;
                if (!cb.PreviewRename(tag, newName, out vpbSaysMerge))
                    return Err("bad_request", "VPB refuses this rename (its own preview). Nothing was renamed.");
                if (vpbSaysMerge) collisions.Add(newName);
            }
            if (collisions.Count > 0)
                return Err("bad_request", "renaming '" + tag + "' to '" + newName + "' would MERGE into a tag "
                    + "that already exists: " + string.Join(", ", collisions.ToArray()) + ". That cannot be "
                    + "undone, so it is mode merge_tags of the VPB tag-delete tool, which the user's client can ask about. "
                    + "Nothing was renamed.");
            // Renaming back must undo it: VPB's rule would also catch every
            // "<newName> ..." tag left AFTER this rename that is not one of its targets. A tag this
            // rename itself moves away (one of `pairs`' sources) is not left, so it is no obstacle.
            var froms = new List<string>();
            foreach (string[] p in pairs) froms.Add(p[0]);
            var fromSet = new HashSet<string>(froms, StringComparer.Ordinal);
            var swept = new List<string>();
            foreach (string v in VpbSorted(vocab))
                if (v.Length > newName.Length && v.StartsWith(newName, StringComparison.OrdinalIgnoreCase)
                    && v[newName.Length] == ' ' && !tos.Contains(v) && !fromSet.Contains(v))
                    swept.Add("'" + v + "'");
            if (swept.Count > 0)
                return Err("bad_request", "renaming back ('" + newName + "' to '" + tag + "') would also rename "
                    + string.Join(", ", swept.ToArray()) + " (VPB renames every '" + newName + " ...' tag), so "
                    + "this rename could not be undone. Choose another name. Nothing was renamed.");

            List<VpbTagCategoryBinding.Row> cats = cb.List();
            Dictionary<string, long> catBefore = cb.Assignments();
            Dictionary<string, List<string[]>> itemsBefore = VpbItemsOf(cb, froms);
            int linksBefore = 0;
            foreach (var list in itemsBefore.Values) linksBefore += list.Count;

            int moved;
            bool ok = cb.RenameTag(tag, newName, out moved);
            string failure = cb.WriteError;
            bool keptAll = true;
            string categoryError = null;
            // VPB's rename makes new rows without a category; put each back. After a rename that threw,
            // only on the new names that exist: VPB's assign would CREATE a missing one.
            HashSet<string> landed = null;
            if (failure != null)
            {
                try { landed = VpbVocabulary(ts); }
                catch (InvalidOperationException) { }   // the read-back below reports it
            }
            if (ok || landed != null)
            {
                var byCategory = new Dictionary<long, List<string>>();
                foreach (string[] p in pairs)
                {
                    long id;
                    if (!catBefore.TryGetValue(p[0], out id)) continue;
                    if (landed != null && !landed.Contains(p[1])) continue;
                    List<string> list;
                    if (!byCategory.TryGetValue(id, out list)) byCategory[id] = list = new List<string>();
                    list.Add(p[1]);
                }
                foreach (var kv in byCategory)
                    if (!cb.AssignBatch(kv.Value, kv.Key))
                    {
                        keptAll = false;
                        categoryError = cb.WriteError ?? categoryError;
                    }
            }

            var c = new JSONClass();
            c["tag"] = tag;
            c["newName"] = newName;
            HashSet<string> vocabAfter;
            Dictionary<string, long> catAfter;
            Dictionary<string, List<string[]>> itemsAfter;
            try
            {
                vocabAfter = VpbVocabulary(ts);
                catAfter = cb.Assignments();
                itemsAfter = VpbItemsOf(cb, new List<string>(tos));
            }
            catch (InvalidOperationException e)
            {
                c["gallery"] = VpbRefreshGallery(froms);
                return Err("provider_error", (ok ? "VPB reported the rename" : VpbFailure(failure))
                    + ", but reading it back failed (" + e.Message + "). " + VpbMayHaveLanded, c);
            }
            var rows = new JSONArray();
            var notRenamed = new List<string>();
            var categoryNotKept = new List<string>();
            foreach (string[] p in pairs)
            {
                var r = new JSONClass();
                r["from"] = p[0];
                r["to"] = p[1];
                r["items"].AsInt = itemsBefore[p[0]].Count;
                r["itemsAfter"].AsInt = itemsAfter[p[1]].Count;
                long had;
                bool hadCategory = catBefore.TryGetValue(p[0], out had);
                r["tagCategory"] = hadCategory ? VpbCategoryLabel(cats, cats, had) : "";
                rows.Add(r);
                if (vocabAfter.Contains(p[0]) || !vocabAfter.Contains(p[1])
                    || itemsAfter[p[1]].Count < itemsBefore[p[0]].Count)
                    notRenamed.Add(p[0]);
                long now;
                if (hadCategory && (!catAfter.TryGetValue(p[1], out now) || now != had)) categoryNotKept.Add(p[1]);
            }
            c["renamed"] = rows;
            c["itemLinksMoved"].AsInt = moved;
            c["vpbCountAgrees"].AsBool = moved == linksBefore;
            c["notRenamed"] = VpbStrings(notRenamed);
            c["categoryNotKept"] = VpbStrings(categoryNotKept);
            if (categoryError != null) c["categoryError"] = categoryError;
            c["undo"] = "rename_tag with tag '" + newName + "' and newName '" + tag + "'";
            c["means"] = "renamed: each tag VPB renamed (the tag and its '<tag> ...' children), its item count "
                + "before and after, and the category it was put back in; vpbCountAgrees: VPB's own count of "
                + "moved links equals the links read before";
            if (!ok)
                return VpbWriteFailed(failure, "'notRenamed' shows what it holds now.", froms, c);
            c["gallery"] = VpbRefreshGallery(froms);
            if (!keptAll && categoryNotKept.Count == 0) categoryNotKept.Add("(VPB reported a failed re-assign)");
            c["complete"].AsBool = notRenamed.Count == 0 && categoryNotKept.Count == 0;
            return Ok(c);
        }

        /// <summary>delete_tag: VPB's purge -- every item link of the tag and its row. The tag's category
        /// and items are read BEFORE, from VPB's whole link table, to rebuild it; the read-back says it
        /// is gone, and VPB's own count is checked against the links read.</summary>
        JSONNode VpbDeleteTag(VpbTagBinding ts, VpbTagCategoryBinding cb, JSONNode args)
        {
            string tag, why;
            if (!TryVpbTagName(args["tag"], "'tag'", out tag, out why)) return Err("bad_request", why);
            if (!VpbVocabulary(ts).Contains(tag))
                return Err("bad_request", "not in VPB's tag list: " + tag + ". Nothing was deleted.");
            List<VpbTagCategoryBinding.Row> cats = cb.List();
            JSONClass category = VpbTagCategoryOf(cb.Assignments(), cats, tag);
            List<string[]> items = VpbItemsOf(cb, new[] { tag })[tag];

            var c = new JSONClass();
            c["tag"] = tag;
            if (category != null) c["tagCategory"] = category;
            int budget = VpbRebuildItemCap;
            VpbPutItems(c, items, VpbAddableCategories(ts), ref budget);
            c["rebuild"] = "to undo: add_tags with this tag to each item (category = its gallery tab), then "
                + "set_tag_category if it had one; items with a note cannot be put back by add_tags";

            int removed;
            bool ok = cb.PurgeTag(tag, out removed);
            string failure = cb.WriteError;
            bool stillListed;
            int linksLeft;
            try
            {
                stillListed = VpbVocabulary(ts).Contains(tag);
                linksLeft = VpbItemsOf(cb, new[] { tag })[tag].Count;
            }
            catch (InvalidOperationException e)
            {
                c["gallery"] = VpbRefreshGallery(new[] { tag });
                return Err("provider_error", (ok ? "VPB reported the tag deleted" : VpbFailure(failure))
                    + ", but reading it back failed (" + e.Message + "). " + VpbMayHaveLanded, c);
            }
            c["itemLinksRemoved"].AsInt = removed;
            c["vpbCountAgrees"].AsBool = removed == items.Count;
            c["stillListed"].AsBool = stillListed;
            c["linksLeft"].AsInt = linksLeft;
            if (!ok)
                return VpbWriteFailed(failure, "'stillListed' and 'linksLeft' show what it holds now.", new[] { tag }, c);
            c["gallery"] = VpbRefreshGallery(new[] { tag });
            if (stillListed)
                return Err("provider_error", "VPB reported the tag deleted, but it is still listed on read-back.", c);
            c["complete"].AsBool = linksLeft == 0;
            return Ok(c);
        }

        /// <summary>merge_tags: VPB copies every item link of the sources onto `into` (created if
        /// missing) and deletes the sources. `into` keeps its own category; each source's category and
        /// items, and the items `into` carried before, are read BEFORE and returned, to rebuild it.</summary>
        JSONNode VpbMergeTags(VpbTagBinding ts, VpbTagCategoryBinding cb, JSONNode args)
        {
            List<string> asked;
            string into, why;
            if (!TryReadVpbTags(args["tags"], out asked, out why)) return Err("bad_request", why);
            if (!TryVpbTagName(args["into"], "'into'", out into, out why)) return Err("bad_request", why);
            HashSet<string> vocab = VpbVocabulary(ts);
            var sources = new List<string>();
            var unknown = new List<string>();
            foreach (string t in asked)
            {
                string norm = t.Trim().ToLowerInvariant();
                if (vocab.Contains(norm)) { if (!sources.Contains(norm)) sources.Add(norm); }
                else unknown.Add(t);
            }
            if (unknown.Count > 0)
                return Err("bad_request", "not in VPB's tag list: " + string.Join(", ", unknown.ToArray())
                    + ". Nothing was merged.");
            var real = new List<string>();
            foreach (string s in sources) if (!string.Equals(s, into, StringComparison.Ordinal)) real.Add(s);
            if (real.Count == 0)
                return Err("bad_request", "'tags' names only the target itself; nothing would be merged.");

            List<VpbTagCategoryBinding.Row> cats = cb.List();
            Dictionary<string, long> assigned = cb.Assignments();
            var wanted = new List<string>(real);
            wanted.Add(into);
            Dictionary<string, List<string[]>> itemsBefore = VpbItemsOf(cb, wanted);
            bool intoExisted = vocab.Contains(into);
            HashSet<string> addable = VpbAddableCategories(ts);

            var c = new JSONClass();
            c["into"] = into;
            c["intoExisted"].AsBool = intoExisted;
            JSONClass intoCategory = VpbTagCategoryOf(assigned, cats, into);
            if (intoCategory != null) c["intoTagCategory"] = intoCategory;
            int budget = VpbRebuildItemCap;
            // The items `into` carried BEFORE: the rebuild removes the target only
            // from the items not listed here.
            var intoBefore = new JSONClass();
            VpbPutItems(intoBefore, itemsBefore[into], addable, ref budget);
            c["intoBefore"] = intoBefore;
            var srcs = new JSONArray();
            var expected = new HashSet<string>(StringComparer.Ordinal);
            foreach (string[] it in itemsBefore[into]) expected.Add(VpbLinkKey(it));
            int sourceLinks = 0;
            foreach (string s in real)
            {
                var row = new JSONClass();
                row["tag"] = s;
                JSONClass sc = VpbTagCategoryOf(assigned, cats, s);
                if (sc != null) row["tagCategory"] = sc;
                VpbPutItems(row, itemsBefore[s], addable, ref budget);
                srcs.Add(row);
                sourceLinks += itemsBefore[s].Count;
                foreach (string[] it in itemsBefore[s]) expected.Add(VpbLinkKey(it));
            }
            c["sources"] = srcs;
            c["rebuild"] = "to undo: for each source, add_tags to its items and set_tag_category if it had "
                + "one; then remove_tags of the target from every item not in intoBefore";

            int moved;
            bool ok = cb.MergeTags(sources, into, out moved);
            string failure = cb.WriteError;
            HashSet<string> vocabAfter;
            List<string[]> intoAfter;
            try
            {
                vocabAfter = VpbVocabulary(ts);
                intoAfter = VpbItemsOf(cb, new[] { into })[into];
            }
            catch (InvalidOperationException e)
            {
                c["gallery"] = VpbRefreshGallery(real);
                return Err("provider_error", (ok ? "VPB reported the merge" : VpbFailure(failure))
                    + ", but reading it back failed (" + e.Message + "). " + VpbMayHaveLanded, c);
            }
            var notRemoved = new List<string>();
            foreach (string s in real) if (vocabAfter.Contains(s)) notRemoved.Add(s);
            // Every source item must now carry `into`.
            var carried = new HashSet<string>(StringComparer.Ordinal);
            foreach (string[] it in intoAfter) carried.Add(VpbLinkKey(it));
            int notMoved = 0;
            foreach (string key in expected) if (!carried.Contains(key)) notMoved++;
            c["itemLinksMoved"].AsInt = moved;
            c["vpbCountAgrees"].AsBool = moved == sourceLinks;
            c["notRemoved"] = VpbStrings(notRemoved);
            c["intoItemsAfter"].AsInt = intoAfter.Count;
            c["itemsNotMoved"].AsInt = notMoved;
            if (!ok)
                return VpbWriteFailed(failure, "'notRemoved' shows what it holds now.", real, c);
            c["gallery"] = VpbRefreshGallery(real);
            c["complete"].AsBool = notRemoved.Count == 0 && notMoved == 0 && vocabAfter.Contains(into);
            return Ok(c);
        }

        /// <summary>rename_tag_category: by its exact name; a new name another category has (or has
        /// in another case) is refused. Read back by id.</summary>
        JSONNode VpbRenameTagCategory(VpbTagCategoryBinding cb, JSONNode args)
        {
            string name = args["tagCategory"] != null ? (args["tagCategory"].Value ?? "").Trim() : "";
            string newName, why;
            if (!TryVpbCategoryName(args["newName"], "'newName'", out newName, out why)) return Err("bad_request", why);
            List<VpbTagCategoryBinding.Row> cats = cb.List();
            VpbTagCategoryBinding.Row target;
            if (!VpbFindCategoryByName(cats, name, out target))
                return Err("bad_request", "'tagCategory' must name an existing VPB tag category, spelled "
                    + "exactly (case too): " + VpbCategoryNames(cats) + ".");
            if (string.Equals(target.Name, newName, StringComparison.Ordinal))
                return Err("bad_request", "'newName' is the category's own name");
            foreach (var row in cats)
            {
                if (row.Id == target.Id) continue;
                if (string.Equals(row.Name, newName, StringComparison.OrdinalIgnoreCase))
                    return Err("bad_request", "a tag category '" + row.Name + "' already exists; two categories "
                        + "cannot share a name (or differ only in case). Nothing was renamed.");
            }
            if (target.Id < 0)
                return Err("provider_error", "VPB lists the category '" + target.Name + "' with id " + target.Id
                    + "; VPB's rename ignores a negative id, so nothing was renamed.");
            bool ok = cb.RenameCategory(target.Id, newName);
            string failure = cb.WriteError;
            var c = new JSONClass();
            c["before"] = target.Name;
            List<VpbTagCategoryBinding.Row> after;
            try { after = cb.List(); }
            catch (InvalidOperationException e)
            {
                c["gallery"] = VpbRefreshGallery();
                return Err("provider_error", (ok ? "VPB reported the rename" : VpbFailure(failure))
                    + ", but reading it back failed (" + e.Message + "). " + VpbMayHaveLanded, c);
            }
            VpbTagCategoryBinding.Row now;
            bool found = VpbFindCategory(after, target.Id, out now);
            c["after"] = found ? now.Name : "";
            if (found) c["tagCategory"] = VpbCategoryJson(now);
            if (!ok)
                return VpbWriteFailed(failure, "", null, c);
            c["gallery"] = VpbRefreshGallery();
            if (!found || !string.Equals(now.Name, newName, StringComparison.Ordinal))
                return Err("provider_error", "VPB reported the rename, but the category reads back as '"
                    + (found ? now.Name : "(gone)") + "'.", c);
            c["undo"] = "rename_tag_category with tagCategory '" + newName + "' and newName '" + target.Name + "'";
            return Ok(c);
        }

        /// <summary>set_tag_category_color: `#RRGGBB`, as VPB's own editor writes. Read back by id.</summary>
        JSONNode VpbSetTagCategoryColor(VpbTagCategoryBinding cb, JSONNode args)
        {
            string name = args["tagCategory"] != null ? (args["tagCategory"].Value ?? "").Trim() : "";
            string color = args["color"] != null ? (args["color"].Value ?? "").Trim() : "";
            if (!IsVpbHexColor(color))
                return Err("bad_request", "'color' is required: #RRGGBB (e.g. #4C6B8C), not '" + color + "'");
            List<VpbTagCategoryBinding.Row> cats = cb.List();
            VpbTagCategoryBinding.Row target;
            if (!VpbFindCategoryByName(cats, name, out target))
                return Err("bad_request", "'tagCategory' must name an existing VPB tag category, spelled "
                    + "exactly (case too): " + VpbCategoryNames(cats) + ".");
            if (target.Id < 0)
                return Err("provider_error", "VPB lists the category '" + target.Name + "' with id " + target.Id
                    + "; VPB's recolour ignores a negative id, so nothing changed.");
            bool ok = cb.SetCategoryColor(target.Id, color);
            string failure = cb.WriteError;
            var c = new JSONClass();
            c["tagCategory"] = target.Name;
            c["before"] = target.Color;
            List<VpbTagCategoryBinding.Row> after;
            try { after = cb.List(); }
            catch (InvalidOperationException e)
            {
                c["gallery"] = VpbRefreshGallery();
                return Err("provider_error", (ok ? "VPB reported the colour set" : VpbFailure(failure))
                    + ", but reading it back failed (" + e.Message + "). " + VpbMayHaveLanded, c);
            }
            VpbTagCategoryBinding.Row now;
            bool found = VpbFindCategory(after, target.Id, out now);
            c["after"] = found ? now.Color : "";
            if (!ok)
                return VpbWriteFailed(failure, "", null, c);
            c["gallery"] = VpbRefreshGallery();
            if (!found || !string.Equals(now.Color, color, StringComparison.OrdinalIgnoreCase))
                return Err("provider_error", "VPB reported the colour set, but the category reads back as '"
                    + (found ? now.Color : "(gone)") + "'.", c);
            // VPB stores any colour string up to 16 characters (its YAML import writes them as given);
            // this mode sets only #RRGGBB, so an old colour of another form is said, not offered back
            // as an undo it would refuse.
            c["undo"] = IsVpbHexColor(target.Color)
                ? "set_tag_category_color with color '" + target.Color + "'"
                : "the old colour '" + target.Color + "' is not #RRGGBB, which this mode sets; restore it in "
                    + "VPB's Tag Editor (Category, then Manage categories, then Color)";
            return Ok(c);
        }

        /// <summary>VPB's own refresh after a category write -- GalleryPanel.AfterTagCategoryChange,
        /// what its Tag Editor calls -- on every gallery panel. Never throws: a panel that
        /// cannot be refreshed is counted, and the database write stands either way.</summary>
        static JSONClass VpbRefreshGallery()
        {
            return VpbRefreshGallery(null);
        }

        const BindingFlags VpbInstance = BindingFlags.Instance | BindingFlags.Public | BindingFlags.NonPublic;

        /// <summary>With `gone` (the tag names a rename, merge or purge removed): first what VPB's own
        /// handlers for those run (GalleryPanel.UserTags.cs) -- InvalidateTags(), then
        /// RefreshFilesThenUpdateTabs(true) -- then AfterTagCategoryChange. A panel still FILTERING
        /// on a gone name (VPB's private activeUserTags, READ only, never written) is reported in
        /// `staleFilters`.</summary>
        static JSONClass VpbRefreshGallery(ICollection<string> gone)
        {
            var r = new JSONClass();
            int refreshed = 0, failed = 0, skippedInactive = 0;
            string why = null;
            var stale = new JSONArray();
            var goneSet = gone != null ? new HashSet<string>(gone, StringComparer.OrdinalIgnoreCase) : null;
            try
            {
                Type g = null;
                try { g = VpbGalleryTypeSource(); } catch (Exception) { }
                FieldInfo single = g != null ? g.GetField("singleton", VpbStatic) : null;
                // The private list behind VPB's public `Panels` property (which only returns it).
                FieldInfo panelsField = g != null
                    ? g.GetField("panels", BindingFlags.Instance | BindingFlags.Public | BindingFlags.NonPublic)
                    : null;
                if (g == null) why = "VPB.Gallery was not found, so no open gallery was refreshed";
                else if (single == null || panelsField == null)
                    why = "VPB.Gallery has no singleton or panel list, so no open gallery was refreshed";
                else
                {
                    object gallery = single.GetValue(null);
                    var panels = gallery != null ? panelsField.GetValue(gallery) as IEnumerable : null;
                    if (panels != null)
                    {
                        int index = -1;
                        foreach (object p in panels)
                        {
                            index++;
                            if (p == null) continue;
                            Type pt = p.GetType();
                            MethodInfo m = pt.GetMethod("AfterTagCategoryChange", VpbInstance, null, Type.EmptyTypes, null);
                            MethodInfo inval = null, files = null;
                            if (goneSet != null)
                            {
                                inval = pt.GetMethod("InvalidateTags", VpbInstance, null, Type.EmptyTypes, null);
                                files = pt.GetMethod("RefreshFilesThenUpdateTabs", VpbInstance, null,
                                    new[] { typeof(bool) }, null);
                            }
                            if (m == null || (goneSet != null && (inval == null || files == null)))
                            {
                                why = m == null ? "GalleryPanel.AfterTagCategoryChange was not found"
                                    : "GalleryPanel.InvalidateTags / RefreshFilesThenUpdateTabs were not found";
                                failed++;
                                continue;
                            }
                            // VPB's RefreshFiles stops the panel's loading, then restarts it with
                            // StartCoroutine, which Unity refuses on an inactive panel (an error, and
                            // loading never restarts). VPB's own handlers refresh only the active
                            // panel, so a hidden one gets only the category refresh. GalleryPanel is
                            // a MonoBehaviour (VPB.dll 0.32.688); anything else cannot be judged, so
                            // it is skipped too.
                            var behaviour = p as UnityEngine.MonoBehaviour;
                            bool tagRefresh = goneSet != null && behaviour != null && behaviour.isActiveAndEnabled;
                            if (goneSet != null && !tagRefresh) skippedInactive++;
                            try
                            {
                                if (tagRefresh)
                                {
                                    inval.Invoke(p, null);
                                    files.Invoke(p, new object[] { true });
                                }
                                m.Invoke(p, null);
                                refreshed++;
                            }
                            catch (Exception) { failed++; }
                            if (goneSet == null) continue;
                            // READ only: which gone names this panel still filters on.
                            FieldInfo active = pt.GetField("activeUserTags", VpbInstance);
                            var filters = active != null ? active.GetValue(p) as IEnumerable<string> : null;
                            if (filters == null) continue;
                            var hit = new List<string>();
                            foreach (string f in filters) if (f != null && goneSet.Contains(f)) hit.Add(f);
                            if (hit.Count == 0) continue;
                            var row = new JSONClass();
                            row["panel"].AsInt = index;
                            row["tags"] = VpbStrings(VpbSorted(hit));
                            stale.Add(row);
                        }
                    }
                }
            }
            catch (Exception e) { why = "the gallery refresh failed: " + e.Message; }
            r["refreshedPanels"].AsInt = refreshed;
            r["failedPanels"].AsInt = failed;
            if (why != null) r["why"] = why;
            if (goneSet != null)
            {
                // Hidden panels: category refresh only; VPB refreshes their files when shown.
                r["skippedInactivePanels"].AsInt = skippedInactive;
                r["staleFilters"] = stale;
                if (stale.Count > 0)
                    r["staleMeans"] = "these gallery panels still filter on a tag that no longer exists; "
                        + "clear it in that panel's tag filter";
            }
            return r;
        }
    }
}
