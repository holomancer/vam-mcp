// SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
//
// VPB-SHAPED FAKES for the user-tag adapter. The bridge reaches VPB's tag store by reflection, so the
// risk lives in the BINDING: a member renamed, an overload picked wrongly, an out-parameter
// mis-declared. Faking the store behind an interface would test none of that, so these types copy the
// MEMBER SHAPES of VPB.dll 0.32.688 (read from its metadata) and the bridge's REAL reflection runs
// against them:
//   VPB.VpbLocalDatabase (internal static class): TryReadAllGalleryUserTagNames(List<string>),
//     TryLoadGalleryUserTagsForCategory(string, Dictionary<string, HashSet<string>>),
//     TryGetGalleryUserTagsForRow(string, string, string, HashSet<string>) -- plus a 5-arg overload
//     taking a Connection first, which is why the bridge must bind by parameter types,
//     TryAssignGalleryUserTagsToRow / TryRemoveGalleryUserTagsFromRow(string, string, string,
//     IEnumerable<string>, out int), IsGalleryAllVarPseudoCategory(string).
//   VPB.VamHookPlugin: public static `singleton`, private `List<Gallery.Category> m_GalleryCategories`.
//   VPB.Gallery.Category (struct): public string `name`.
// Row keys are pkgUid + U+001F + internalPath, as VPB's FormatCatMemRowLookupKey builds them.
using System;
using System.Collections.Generic;

namespace VamMcp.Tests.FakeVpb
{
    internal sealed class Connection { }

    /// <summary>The fake's database: (category, pkg, path) -> tags, plus a vocabulary.</summary>
    internal static class Store
    {
        public static readonly Dictionary<string, HashSet<string>> Rows =
            new Dictionary<string, HashSet<string>>(StringComparer.Ordinal);
        public static readonly List<string> Vocabulary = new List<string>();
        /// <summary>Keys added verbatim to every category load, to simulate a malformed key.</summary>
        public static readonly List<string> ExtraLoadKeys = new List<string>();
        /// <summary>Make the next assign/remove return false without writing.</summary>
        public static bool FailWrites;
        /// <summary>A tag the fake will claim to assign but silently drop (VPB's cap, say).</summary>
        public static string SilentlyDrop;
        public static int AssignCalls;
        public static List<string> LastAssigned = new List<string>();

        // ---- tag CATEGORIES (gallery_user_tag_category + gallery_user_tag.category_id) ----
        /// <summary>id -> (name, color), in insertion order.</summary>
        public static readonly List<KeyValuePair<long, string[]>> Categories =
            new List<KeyValuePair<long, string[]>>();
        /// <summary>normalised tag name -> category id (absent = no category).</summary>
        public static readonly Dictionary<string, long> TagCategory =
            new Dictionary<string, long>(StringComparer.OrdinalIgnoreCase);
        public static long NextCategoryId = 1;
        /// <summary>Make the next category create / assign return false without writing.</summary>
        public static bool FailCategoryWrites;
        /// <summary>A tag the batch assign will claim to set but silently skip.</summary>
        public static string SilentlyDropCategoryTag;
        /// <summary>Create returns true with an id that names no category (a lying store).</summary>
        public static bool CreateReturnsUnknownId;
        /// <summary>Create returns true with THIS id and writes nothing (a store that answers with
        /// another category's id).</summary>
        public static long? CreateReturnsId;
        /// <summary>After the next successful category write, every category READ fails (the
        /// write landed; the read-back cannot see it).</summary>
        public static bool BreakCategoryReadsAfterWrite;
        public static bool CategoryReadsBroken;
        public static int CategoryCreateCalls, CategoryAssignCalls;
        public static long LastAssignedCategoryId;
        // ---- delete, rename, recolour and merge ----
        public static int CategoryDeleteCalls;
        /// <summary>Delete returns true but leaves the category row (a lying store).</summary>
        public static bool DeleteKeepsRow;
        /// <summary>Delete returns true but this tag keeps pointing at the deleted id (category delete),
        /// stays listed (tag purge), or stays behind (merge source).</summary>
        public static string DeleteKeepsTag;
        /// <summary>Category rename / recolour return true but change nothing (a lying store).</summary>
        public static bool RenameIgnored;
        /// <summary>Merge deletes its sources but moves none of their links onto the target.</summary>
        public static bool MergeDropsLinks;
        /// <summary>VPB's reported link count is one more than the links it touched.</summary>
        public static bool MiscountLinks;
        public static bool RenameDropsLinks;
        /// <summary>A tag rename commits, then reports failure.</summary>
        public static bool RenameTagReturnsFalse;
        /// <summary>The next tag or category write commits, then throws (a store that fails late).</summary>
        public static bool ThrowAfterWrite;
        /// <summary>Putting a category back on tags throws and changes nothing.</summary>
        public static bool AssignThrows;
        public static void MaybeThrow()
        {
            if (!ThrowAfterWrite) return;
            ThrowAfterWrite = false;
            throw new InvalidOperationException("database is locked");
        }
        public static int TagAdminCalls;

        public const char Sep = (char)31;

        public static void Reset()
        {
            Rows.Clear(); Vocabulary.Clear(); ExtraLoadKeys.Clear();
            FailWrites = false; SilentlyDrop = null; AssignCalls = 0; LastAssigned = new List<string>();
            Categories.Clear(); TagCategory.Clear(); NextCategoryId = 1;
            FailCategoryWrites = false; SilentlyDropCategoryTag = null; CreateReturnsUnknownId = false;
            CreateReturnsId = null; BreakCategoryReadsAfterWrite = false; CategoryReadsBroken = false;
            CategoryCreateCalls = 0; CategoryAssignCalls = 0; LastAssignedCategoryId = 0;
            CategoryDeleteCalls = 0; DeleteKeepsRow = false; DeleteKeepsTag = null;
            RenameIgnored = false; TagAdminCalls = 0; MergeDropsLinks = false; MiscountLinks = false;
            RenameTagReturnsFalse = false; RenameDropsLinks = false; ThrowAfterWrite = false; AssignThrows = false;
            Gallery.singleton = null;
        }

        public static long SeedCategory(string name, string color)
        {
            long id = NextCategoryId++;
            Categories.Add(new KeyValuePair<long, string[]>(id, new[] { name, color }));
            return id;
        }

        public static string CategoryName(long id)
        {
            foreach (var kv in Categories) if (kv.Key == id) return kv.Value[0];
            return null;
        }

        public static string Key(string cat, string pkg, string path)
        {
            return cat + "|" + pkg + Sep + path;
        }

        public static void Seed(string cat, string pkg, string path, params string[] tags)
        {
            HashSet<string> set;
            if (!Rows.TryGetValue(Key(cat, pkg, path), out set))
            {
                set = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
                Rows[Key(cat, pkg, path)] = set;
            }
            foreach (var t in tags)
            {
                set.Add(t);
                if (!Vocabulary.Contains(t)) Vocabulary.Add(t);
            }
        }
    }

    internal static class VpbLocalDatabase
    {
        internal static bool TryReadAllGalleryUserTagNames(List<string> namesOut)
        {
            namesOut.Clear();
            namesOut.AddRange(Store.Vocabulary);
            return true;
        }

        internal static bool TryLoadGalleryUserTagsForCategory(
            string categoryTitle, Dictionary<string, HashSet<string>> tagsByRowKey)
        {
            tagsByRowKey.Clear();
            string prefix = categoryTitle + "|";
            foreach (var kv in Store.Rows)
            {
                if (!kv.Key.StartsWith(prefix, StringComparison.Ordinal) || kv.Value.Count == 0)
                    continue;
                tagsByRowKey[kv.Key.Substring(prefix.Length)] =
                    new HashSet<string>(kv.Value, StringComparer.OrdinalIgnoreCase);
            }
            foreach (var k in Store.ExtraLoadKeys)
                tagsByRowKey[k] = new HashSet<string>(new[] { "orphan" });
            return true;
        }

        internal static bool TryGetGalleryUserTagsForRow(
            Connection conn, string categoryTitle, string pkgUid, string internalPath,
            HashSet<string> outNames)
        {
            throw new InvalidOperationException("the bridge bound the Connection overload");
        }

        internal static bool TryGetGalleryUserTagsForRow(
            string categoryTitle, string pkgUid, string internalPath, HashSet<string> outNames)
        {
            outNames.Clear();
            HashSet<string> set;
            if (Store.Rows.TryGetValue(Store.Key(categoryTitle, pkgUid, internalPath), out set))
                foreach (var t in set) outNames.Add(t);
            return true;
        }

        internal static bool TryAssignGalleryUserTagsToRow(
            string categoryTitle, string pkgUid, string internalPath,
            IEnumerable<string> normalizedTagNames, out int inserted)
        {
            inserted = 0;
            Store.AssignCalls++;
            Store.LastAssigned = new List<string>(normalizedTagNames);
            if (Store.FailWrites) return false;
            foreach (var raw in Store.LastAssigned)
            {
                // VPB normalises every name: NormalizeGalleryUserTagName = Trim().ToLowerInvariant()
                // (IL). The fake must too, or a reply that echoes the caller's spelling instead of
                // what VPB stored would pass here and be wrong in VaM.
                string t = raw.Trim().ToLowerInvariant();
                if (t == Store.SilentlyDrop) continue;
                Store.Seed(categoryTitle, pkgUid, internalPath, t);
                inserted++;
            }
            return true;
        }

        internal static bool TryRemoveGalleryUserTagsFromRow(
            string categoryTitle, string pkgUid, string internalPath,
            IEnumerable<string> normalizedTagNames, out int deleted)
        {
            deleted = 0;
            if (Store.FailWrites) return false;
            HashSet<string> set;
            if (!Store.Rows.TryGetValue(Store.Key(categoryTitle, pkgUid, internalPath), out set))
                return true;
            foreach (var t in normalizedTagNames)
                if (set.Remove(t)) deleted++;
            return true;
        }

        internal static bool IsGalleryAllVarPseudoCategory(string category)
        {
            return !string.IsNullOrEmpty(category) && category.Trim() == "ALL VAR";
        }

        // ---- tag categories: member shapes from VPB.dll 0.32.688's metadata, behaviour from VPB's
        // source (VpbLocalDatabase.GalleryUserTagCategories.cs): names keep their case and are unique
        // case-sensitively; create is INSERT OR IGNORE then select-by-name; the batch assign CREATES
        // a tag row for an unknown name; categoryId < 0 clears.

        internal struct GalleryUserTagCategoryInfo
        {
            public long Id;
            public string Name;
            public string Color;
        }

        static string NormCategoryName(string raw)
        {
            if (string.IsNullOrEmpty(raw)) return "";
            string s = raw.Trim();
            if (s.Length == 0 || s.Length > 64) return "";
            foreach (char c in s)
            {
                if (c == '\0' || c == '\n' || c == '\r') return "";
                if (c != '\t' && char.IsControl(c)) return "";
            }
            return s;
        }

        internal static bool TryListGalleryUserTagCategories(List<GalleryUserTagCategoryInfo> rowsOut)
        {
            if (rowsOut == null || Store.CategoryReadsBroken) return false;
            rowsOut.Clear();
            var sorted = new List<KeyValuePair<long, string[]>>(Store.Categories);
            sorted.Sort((a, b) => string.Compare(a.Value[0], b.Value[0], StringComparison.OrdinalIgnoreCase));
            foreach (var kv in sorted)
                rowsOut.Add(new GalleryUserTagCategoryInfo { Id = kv.Key, Name = kv.Value[0], Color = kv.Value[1] });
            return true;
        }

        internal static bool TryCreateGalleryUserTagCategory(string name, string colorHex, out long categoryId)
        {
            categoryId = -1;
            Store.CategoryCreateCalls++;
            string n = NormCategoryName(name);
            string c = colorHex == null ? "" : colorHex.Trim();
            if (Store.FailCategoryWrites || n.Length == 0 || c.Length == 0 || c.Length > 16) return false;
            if (Store.CreateReturnsUnknownId) { categoryId = 9999; return true; }
            if (Store.CreateReturnsId.HasValue) { categoryId = Store.CreateReturnsId.Value; return true; }
            foreach (var kv in Store.Categories)
                if (string.Equals(kv.Value[0], n, StringComparison.Ordinal)) { categoryId = kv.Key; return true; }
            if (Store.Categories.Count >= 512) return false;
            categoryId = Store.SeedCategory(n, c);
            if (Store.BreakCategoryReadsAfterWrite) Store.CategoryReadsBroken = true;
            Store.MaybeThrow();
            return true;
        }

        internal static bool TryAssignGalleryUserTagCategoryBatch(IEnumerable<string> tagNames, long categoryId)
        {
            if (Store.AssignThrows) throw new InvalidOperationException("database is locked");
            Store.CategoryAssignCalls++;
            Store.LastAssignedCategoryId = categoryId;
            if (Store.FailCategoryWrites || tagNames == null) return false;
            foreach (string raw in tagNames)
            {
                string t = (raw ?? "").Trim().ToLowerInvariant();
                if (t.Length == 0) continue;
                if (!Store.Vocabulary.Contains(t)) Store.Vocabulary.Add(t);   // VPB creates the tag row
                if (t == Store.SilentlyDropCategoryTag) continue;
                if (categoryId < 0) Store.TagCategory.Remove(t);
                else Store.TagCategory[t] = categoryId;
            }
            if (Store.BreakCategoryReadsAfterWrite) Store.CategoryReadsBroken = true;
            Store.MaybeThrow();
            return true;
        }

        internal static bool TryReadGalleryUserTagCategoryAssignments(Dictionary<string, long> mapOut)
        {
            if (mapOut == null || Store.CategoryReadsBroken) return false;
            mapOut.Clear();
            foreach (var kv in Store.TagCategory) mapOut[kv.Key] = kv.Value;
            return true;
        }

        /// <summary>VPB: clear the category from every tag that has it, then delete the row
        /// (VpbLocalDatabase.GalleryUserTagCategories.cs). A negative id is refused.</summary>
        internal static bool TryDeleteGalleryUserTagCategory(long categoryId)
        {
            Store.CategoryDeleteCalls++;
            if (Store.FailCategoryWrites || categoryId < 0) return false;
            foreach (var tag in new List<string>(Store.TagCategory.Keys))
                if (Store.TagCategory[tag] == categoryId && tag != Store.DeleteKeepsTag)
                    Store.TagCategory.Remove(tag);
            if (!Store.DeleteKeepsRow)
                Store.Categories.RemoveAll(kv => kv.Key == categoryId);
            if (Store.BreakCategoryReadsAfterWrite) Store.CategoryReadsBroken = true;
            Store.MaybeThrow();
            return true;
        }

        // ---- VPB's tag admin (VpbLocalDatabase.GalleryUserTags.cs) and category rename / recolour,
        // member shapes from VPB.dll 0.32.688's metadata.

        static string NormTag(string raw)
        {
            if (string.IsNullOrEmpty(raw)) return "";
            string s = raw.Trim().ToLowerInvariant();
            if (s.Length == 0 || s.Length > 512) return "";
            foreach (char c in s)
            {
                if (c == '\0' || c == '\n' || c == '\r') return "";
                if (c != '\t' && char.IsControl(c)) return "";
            }
            return s;
        }

        /// <summary>Move every item link of `from` onto `to` (to created if missing), then drop `from`'s
        /// row -- and with it its category, as VPB's new-row rename and merge do.</summary>
        static void MoveLinks(string from, string to)
        {
            foreach (var set in Store.Rows.Values)
                if (set.Remove(from)) set.Add(to);
            Store.Vocabulary.Remove(from);
            if (!Store.Vocabulary.Contains(to)) Store.Vocabulary.Add(to);
            Store.TagCategory.Remove(from);
        }

        static int LinksOf(string tag)
        {
            int n = 0;
            foreach (var set in Store.Rows.Values) if (set.Contains(tag)) n++;
            return n;
        }

        internal static bool TryPurgeGalleryUserTagGlobally(string normalizedName, out int itemLinksRemoved)
        {
            itemLinksRemoved = 0;
            Store.TagAdminCalls++;
            string n = NormTag(normalizedName);
            if (Store.FailCategoryWrites || n.Length == 0) return false;
            if (!Store.Vocabulary.Contains(n)) return true;   // VPB: no row -> commit, true
            itemLinksRemoved = LinksOf(n) + (Store.MiscountLinks ? 1 : 0);
            foreach (var set in Store.Rows.Values) set.Remove(n);
            if (n != Store.DeleteKeepsTag) Store.Vocabulary.Remove(n);
            Store.TagCategory.Remove(n);
            if (Store.BreakCategoryReadsAfterWrite) Store.CategoryReadsBroken = true;
            Store.MaybeThrow();
            return true;
        }

        internal static bool TryMergeGalleryUserTagsInto(IEnumerable<string> sourceDisplayNames, string rawTargetName,
            out string normalizedTargetOut, out int itemAssignmentsUpdated)
        {
            normalizedTargetOut = NormTag(rawTargetName);
            itemAssignmentsUpdated = 0;
            Store.TagAdminCalls++;
            if (Store.FailCategoryWrites || sourceDisplayNames == null || normalizedTargetOut.Length == 0) return false;
            var sources = new List<string>();
            foreach (var raw in sourceDisplayNames)
            {
                string s = NormTag(raw);
                if (s.Length > 0 && Store.Vocabulary.Contains(s) && !sources.Contains(s)) sources.Add(s);
            }
            if (sources.Count == 0) return false;
            if (!Store.Vocabulary.Contains(normalizedTargetOut)) Store.Vocabulary.Add(normalizedTargetOut);
            foreach (var s in sources)
            {
                if (s == normalizedTargetOut) continue;
                itemAssignmentsUpdated += LinksOf(s);
                if (s == Store.DeleteKeepsTag) continue;   // a lying store keeps one source
                if (Store.MergeDropsLinks)
                {
                    // A lying store: the source's row goes, its links do NOT reach the target.
                    foreach (var set in Store.Rows.Values) set.Remove(s);
                    Store.Vocabulary.Remove(s);
                    Store.TagCategory.Remove(s);
                    continue;
                }
                MoveLinks(s, normalizedTargetOut);
            }
            if (Store.MiscountLinks) itemAssignmentsUpdated++;
            Store.MaybeThrow();
            return true;
        }

        /// <summary>VPB's rename targets: the tag itself and every `tag + " " + rest` child.</summary>
        static List<string[]> RenameTargets(string prefix, string newName)
        {
            var targets = new List<string[]>();
            foreach (var nm in Store.Vocabulary)
            {
                if (string.Equals(nm, prefix, StringComparison.OrdinalIgnoreCase))
                    targets.Add(new[] { nm, newName });
                else if (nm.Length > prefix.Length && nm.StartsWith(prefix, StringComparison.OrdinalIgnoreCase)
                    && nm[prefix.Length] == ' ')
                    targets.Add(new[] { nm, newName + nm.Substring(prefix.Length) });
            }
            return targets;
        }

        internal static bool TryPreviewGalleryUserTagRenameMergeConflict(string rawPrefixName, string rawNewName,
            out string normalizedNewOut, out bool wouldMergeIntoExistingTag)
        {
            normalizedNewOut = NormTag(rawNewName);
            wouldMergeIntoExistingTag = false;
            string prefix = NormTag(rawPrefixName);
            if (prefix.Length == 0 || normalizedNewOut.Length == 0) return false;
            if (string.Equals(prefix, normalizedNewOut, StringComparison.OrdinalIgnoreCase)) return false;
            var targets = RenameTargets(prefix, normalizedNewOut);
            if (targets.Count == 0) return false;
            for (int i = 0; i < targets.Count; i++)
            {
                var t = targets[i];
                bool found = Store.Vocabulary.Contains(t[1]);
                if (found && t[1] != t[0]) wouldMergeIntoExistingTag = true;
                // VPB 0.32.688's DEFECT, as shipped (IL): the prepared statement is Reset() only when
                // a row was found, so after a FREE target the next BindText hits SQLITE_MISUSE,
                // throws, and the catch returns false. Any tag with a "<tag> ..." child whose first
                // target is free is refused by VPB's own preview.
                if (!found && i < targets.Count - 1) return false;
            }
            return true;
        }

        /// <summary>VPB's GalleryUserTagAssignmentRow: one item link with its tag's name.</summary>
        internal struct GalleryUserTagAssignmentRow
        {
            public string TagName;
            public string Category;
            public string PkgUid;
            public string InternalPath;
        }

        /// <summary>The WHOLE item-link table, every category VPB stored (live tab or not), loose rows
        /// (pkg uid "__local__") included -- what VPB's TryReadAllGalleryUserTagAssignments returns.</summary>
        internal static bool TryReadAllGalleryUserTagAssignments(List<GalleryUserTagAssignmentRow> rowsOut)
        {
            if (rowsOut == null || Store.CategoryReadsBroken) return false;
            rowsOut.Clear();
            foreach (var kv in Store.Rows)
            {
                int bar = kv.Key.IndexOf('|');
                int sep = kv.Key.IndexOf(Store.Sep);
                string cat = kv.Key.Substring(0, bar);
                string pkg = kv.Key.Substring(bar + 1, sep - bar - 1);
                string path = kv.Key.Substring(sep + 1);
                foreach (var tag in kv.Value)
                    rowsOut.Add(new GalleryUserTagAssignmentRow
                    { TagName = tag, Category = cat, PkgUid = pkg, InternalPath = path });
            }
            return true;
        }

        internal static bool TryRenameGalleryUserTagPrefixWithChildren(string rawPrefixName, string rawNewName,
            out string normalizedNewOut, out int itemAssignmentsUpdated)
        {
            normalizedNewOut = NormTag(rawNewName);
            itemAssignmentsUpdated = 0;
            Store.TagAdminCalls++;
            string prefix = NormTag(rawPrefixName);
            if (Store.FailCategoryWrites || prefix.Length == 0 || normalizedNewOut.Length == 0) return false;
            if (string.Equals(prefix, normalizedNewOut, StringComparison.OrdinalIgnoreCase)) return false;
            var targets = RenameTargets(prefix, normalizedNewOut);
            if (targets.Count == 0) return false;
            foreach (var t in targets)
            {
                itemAssignmentsUpdated += LinksOf(t[0]);
                MoveLinks(t[0], t[1]);
                if (Store.RenameDropsLinks)
                    // A lying store: the new tag row exists, but one item's link did not move.
                    foreach (var set in Store.Rows.Values) if (set.Remove(t[1])) break;
            }
            if (Store.MiscountLinks) itemAssignmentsUpdated++;
            if (Store.BreakCategoryReadsAfterWrite) Store.CategoryReadsBroken = true;
            Store.MaybeThrow();
            return !Store.RenameTagReturnsFalse;
        }

        internal static bool TryRenameGalleryUserTagCategory(long categoryId, string newName)
        {
            Store.TagAdminCalls++;
            string n = NormCategoryName(newName);
            if (Store.FailCategoryWrites || categoryId < 0 || n.Length == 0) return false;
            for (int i = 0; i < Store.Categories.Count; i++)
            {
                var kv = Store.Categories[i];
                if (kv.Key != categoryId) continue;
                if (!Store.RenameIgnored)
                    Store.Categories[i] = new KeyValuePair<long, string[]>(kv.Key, new[] { n, kv.Value[1] });
            }
            Store.MaybeThrow();
            return true;   // VPB: UPDATE ... WHERE id=? -- true whether or not a row matched
        }

        internal static bool TrySetGalleryUserTagCategoryColor(long categoryId, string colorHex)
        {
            Store.TagAdminCalls++;
            string c = colorHex == null ? "" : colorHex.Trim();
            if (Store.FailCategoryWrites || categoryId < 0 || c.Length == 0 || c.Length > 16) return false;
            for (int i = 0; i < Store.Categories.Count; i++)
            {
                var kv = Store.Categories[i];
                if (kv.Key == categoryId && !Store.RenameIgnored)
                    Store.Categories[i] = new KeyValuePair<long, string[]>(kv.Key, new[] { kv.Value[0], c });
            }
            Store.MaybeThrow();
            return true;
        }
    }

    /// <summary>A VPB with every category member but DELETE: the other category modes must keep
    /// working, and delete must say what is missing.</summary>
    internal static class VpbLocalDatabaseNoDelete
    {
        internal static bool TryReadAllGalleryUserTagNames(List<string> namesOut)
        { return VpbLocalDatabase.TryReadAllGalleryUserTagNames(namesOut); }
        internal static bool TryLoadGalleryUserTagsForCategory(
            string c, Dictionary<string, HashSet<string>> d)
        { return VpbLocalDatabase.TryLoadGalleryUserTagsForCategory(c, d); }
        internal static bool TryGetGalleryUserTagsForRow(
            string c, string p, string i, HashSet<string> o)
        { return VpbLocalDatabase.TryGetGalleryUserTagsForRow(c, p, i, o); }
        internal static bool TryAssignGalleryUserTagsToRow(
            string c, string p, string i, IEnumerable<string> t, out int n)
        { return VpbLocalDatabase.TryAssignGalleryUserTagsToRow(c, p, i, t, out n); }
        internal static bool TryRemoveGalleryUserTagsFromRow(
            string c, string p, string i, IEnumerable<string> t, out int n)
        { return VpbLocalDatabase.TryRemoveGalleryUserTagsFromRow(c, p, i, t, out n); }
        internal static bool IsGalleryAllVarPseudoCategory(string c)
        { return VpbLocalDatabase.IsGalleryAllVarPseudoCategory(c); }
        internal static bool TryListGalleryUserTagCategories(
            List<VpbLocalDatabase.GalleryUserTagCategoryInfo> rowsOut)
        { return VpbLocalDatabase.TryListGalleryUserTagCategories(rowsOut); }
        internal static bool TryCreateGalleryUserTagCategory(string name, string colorHex, out long id)
        { return VpbLocalDatabase.TryCreateGalleryUserTagCategory(name, colorHex, out id); }
        internal static bool TryAssignGalleryUserTagCategoryBatch(IEnumerable<string> tagNames, long id)
        { return VpbLocalDatabase.TryAssignGalleryUserTagCategoryBatch(tagNames, id); }
        internal static bool TryReadGalleryUserTagCategoryAssignments(Dictionary<string, long> mapOut)
        { return VpbLocalDatabase.TryReadGalleryUserTagCategoryAssignments(mapOut); }
    }

    /// <summary>A VPB whose category row struct has a field of another TYPE (Name is not a string):
    /// the binder must say so, not read every name as "".</summary>
    internal static class VpbLocalDatabaseRetypedRow
    {
        internal struct GalleryUserTagCategoryInfo
        {
            public long Id;
            public int Name;
            public string Color;
        }

        internal static bool TryReadAllGalleryUserTagNames(List<string> namesOut)
        { return VpbLocalDatabase.TryReadAllGalleryUserTagNames(namesOut); }
        internal static bool TryLoadGalleryUserTagsForCategory(
            string c, Dictionary<string, HashSet<string>> d)
        { return VpbLocalDatabase.TryLoadGalleryUserTagsForCategory(c, d); }
        internal static bool TryGetGalleryUserTagsForRow(
            string c, string p, string i, HashSet<string> o)
        { return VpbLocalDatabase.TryGetGalleryUserTagsForRow(c, p, i, o); }
        internal static bool TryAssignGalleryUserTagsToRow(
            string c, string p, string i, IEnumerable<string> t, out int n)
        { return VpbLocalDatabase.TryAssignGalleryUserTagsToRow(c, p, i, t, out n); }
        internal static bool TryRemoveGalleryUserTagsFromRow(
            string c, string p, string i, IEnumerable<string> t, out int n)
        { return VpbLocalDatabase.TryRemoveGalleryUserTagsFromRow(c, p, i, t, out n); }
        internal static bool IsGalleryAllVarPseudoCategory(string c)
        { return VpbLocalDatabase.IsGalleryAllVarPseudoCategory(c); }
        internal static bool TryListGalleryUserTagCategories(List<GalleryUserTagCategoryInfo> rowsOut)
        { return rowsOut != null; }
        internal static bool TryCreateGalleryUserTagCategory(string name, string colorHex, out long id)
        { return VpbLocalDatabase.TryCreateGalleryUserTagCategory(name, colorHex, out id); }
        internal static bool TryAssignGalleryUserTagCategoryBatch(IEnumerable<string> tagNames, long id)
        { return VpbLocalDatabase.TryAssignGalleryUserTagCategoryBatch(tagNames, id); }
        internal static bool TryReadGalleryUserTagCategoryAssignments(Dictionary<string, long> mapOut)
        { return VpbLocalDatabase.TryReadGalleryUserTagCategoryAssignments(mapOut); }
    }

    /// <summary>A VPB older than 0.31: every TAG member, no CATEGORY member. The tag modes must keep
    /// working and the category modes must say which VPB they need.</summary>
    internal static class VpbLocalDatabaseNoCategories
    {
        internal static bool TryReadAllGalleryUserTagNames(List<string> namesOut)
        { return VpbLocalDatabase.TryReadAllGalleryUserTagNames(namesOut); }
        internal static bool TryLoadGalleryUserTagsForCategory(
            string c, Dictionary<string, HashSet<string>> d)
        { return VpbLocalDatabase.TryLoadGalleryUserTagsForCategory(c, d); }
        internal static bool TryGetGalleryUserTagsForRow(
            string c, string p, string i, HashSet<string> o)
        { return VpbLocalDatabase.TryGetGalleryUserTagsForRow(c, p, i, o); }
        internal static bool TryAssignGalleryUserTagsToRow(
            string c, string p, string i, IEnumerable<string> t, out int n)
        { return VpbLocalDatabase.TryAssignGalleryUserTagsToRow(c, p, i, t, out n); }
        internal static bool TryRemoveGalleryUserTagsFromRow(
            string c, string p, string i, IEnumerable<string> t, out int n)
        { return VpbLocalDatabase.TryRemoveGalleryUserTagsFromRow(c, p, i, t, out n); }
        internal static bool IsGalleryAllVarPseudoCategory(string c)
        { return VpbLocalDatabase.IsGalleryAllVarPseudoCategory(c); }
    }

    /// <summary>Same as VpbLocalDatabase but MISSING the remove method: the binder must say so.</summary>
    internal static class VpbLocalDatabaseNoRemove
    {
        internal static bool TryReadAllGalleryUserTagNames(List<string> namesOut) { return true; }
        internal static bool TryLoadGalleryUserTagsForCategory(
            string c, Dictionary<string, HashSet<string>> d) { return true; }
        internal static bool TryGetGalleryUserTagsForRow(
            string c, string p, string i, HashSet<string> o) { return true; }
        internal static bool TryAssignGalleryUserTagsToRow(
            string c, string p, string i, IEnumerable<string> t, out int n) { n = 0; return true; }
        internal static bool IsGalleryAllVarPseudoCategory(string c) { return false; }
    }

    /// <summary>VPB.Gallery (a MonoBehaviour in VPB): public static `singleton`, public
    /// `List<GalleryPanel> Panels`, and the nested Category struct the hook's list holds.</summary>
    internal sealed class Gallery
    {
        public static Gallery singleton;

        readonly List<GalleryPanel> panels = new List<GalleryPanel>();
        public List<GalleryPanel> Panels { get { return panels; } }

        internal struct Category
        {
            public string name;
            public string extension;
            public string path;
        }

        /// <summary>Open `count` panels, all active; the last one throws from its refresh when
        /// `oneThrows`. A test hides one with `Panels[i].gameObject.SetActive(false)`.</summary>
        public static Gallery Install(int count, bool oneThrows = false)
        {
            var g = new Gallery();
            for (int i = 0; i < count; i++)
                g.panels.Add(new GalleryPanel { Throws = oneThrows && i == count - 1, enabled = true });
            singleton = g;
            return g;
        }
    }

    /// <summary>VPB.GalleryPanel (a UnityEngine.MonoBehaviour in VPB.dll 0.32.688, Cecil): the PRIVATE
    /// `AfterTagCategoryChange()` VPB's own Tag Editor calls after every category write
    /// (GalleryPanel.TagCategories.cs).</summary>
    internal sealed class GalleryPanel : UnityEngine.MonoBehaviour
    {
        public int Refreshes;
        public bool Throws;
        // The TAG refresh VPB's own rename / merge / purge handlers run first.
        public int TagInvalidations, FileRefreshes;
        public bool LastKeepScroll;

        //: VPB's private filter: the tag names this panel currently filters on (READ only).
#pragma warning disable 0414
        HashSet<string> activeUserTags = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
#pragma warning restore 0414
        public void Filter(params string[] tags) { foreach (var t in tags) activeUserTags.Add(t); }

        public void InvalidateTags()
        {
            if (Throws) throw new InvalidOperationException("panel torn down");
            TagInvalidations++;
        }

        void RefreshFilesThenUpdateTabs(bool keepScroll)
        {
            if (Throws) throw new InvalidOperationException("panel torn down");
            FileRefreshes++;
            LastKeepScroll = keepScroll;
        }

        void AfterTagCategoryChange()
        {
            if (Throws) throw new InvalidOperationException("panel torn down");
            Refreshes++;
        }
    }

    internal sealed class VamHookPlugin
    {
        public static VamHookPlugin singleton;

#pragma warning disable 0414
        List<Gallery.Category> m_GalleryCategories = new List<Gallery.Category>();
#pragma warning restore 0414

        public static void Install(params string[] names)
        {
            var h = new VamHookPlugin();
            foreach (var n in names)
                h.m_GalleryCategories.Add(new Gallery.Category { name = n, extension = "json", path = "" });
            singleton = h;
        }
    }
}
