// SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
// vam-mcp G-037 item 5: mount SEVERAL packages in one call, or re-sync the Persons' catalogs with
// none (`packages: []`). vamctl live-content-refresh did this job; mount_package took one package.
//
// THE SHAPE, and why each part:
//   * every package goes through the SAME MountCoreCo the single mount and wear use (G-24: a
//     composite runs each step through its real path), at PACKAGE level, with fail-fast for a
//     package neither VPB nor VaM knows (B-10), and WITHOUT its per-round catalog rebuild;
//   * ONE catalog rebuild at the end, and ONE deadline for the whole batch (B-08);
//   * with enable:true, the user-disabled packages go FIRST: VaM's own Enable refreshes the index,
//     which unregisters everything mounted from outside AddonPackages (IL of VarPackage.set_Enabled),
//     so enabling after an on-demand mount would undo it;
//   * after the rebuild, every package's entries are RE-READ. Mounts were measured NOT cumulative in
//     July (BACKLOG P3-03, runs 2-3: only the last package stayed addressable) and never re-measured
//     in bulk, so a batch MEASURES its own premise on every call: a package that mounted and then
//     lost its entries is `dropped`, not `mounted`.
// Package-level ONLY: an item-level answer is per item (mount one package with verifyItem, or wear
// the item, which mounts and verifies its own package).
//
// Keep ASCII, Mono-2.0/.NET-3.5, C#5.
using System;
using System.Collections;
using System.Collections.Generic;
using MVR.FileManagement;
using SimpleJSON;
using UnityEngine;

namespace VamMcp
{
    public partial class VamMcpBridge
    {
        // The most packages one call mounts. Mirrored by the hub's schema (tools/content.py
        // MAX_MOUNT_BATCH; a test pins the two together).
        const int MaxMountBatch = 32;

        // The hub fills this per package when the caller sends no timeout; the bridge's own fallback
        // for a direct caller is the same figure.
        const float MountBatchPerPackageSec = 8f;

        /// <summary>The `packages` list as uids, or an error. Null `err` and null list = no batch.</summary>
        static List<string> MountBatchList(JSONNode args, out JSONNode err)
        {
            err = null;
            JSONNode raw = args["packages"];
            JSONArray arr = raw as JSONArray;
            if (arr == null)
            {
                if (raw != null && !string.IsNullOrEmpty(raw.Value))
                    err = Err("bad_request", "'packages' must be a list of package uids");
                return null;
            }
            if (!string.IsNullOrEmpty(args["package"].Value))
            {
                err = Err("bad_request",
                    "give one of 'package' or 'packages', not both");
                return null;
            }
            if (!string.IsNullOrEmpty(args["verifyItem"].Value) || !string.IsNullOrEmpty(args["kind"].Value))
            {
                err = Err("bad_request",
                    "verifyItem and kind take one package; a batch is package-level "
                    + "(wear an item to mount and verify its package)");
                return null;
            }
            if (arr.Count > MaxMountBatch)
            {
                err = Err("bad_request",
                    "at most " + MaxMountBatch + " packages in one call (got "
                    + arr.Count + ")");
                return null;
            }
            var list = new List<string>();
            for (int i = 0; i < arr.Count; i++)
            {
                string uid = arr[i] == null ? "" : (arr[i].Value ?? "");
                int sep = uid.IndexOf(":/");
                if (sep > 0) uid = uid.Substring(0, sep);   // a content path names its package
                if (uid.Length == 0)
                {
                    err = Err("bad_request", "packages[" + i + "] is empty");
                    return null;
                }
                if (!list.Contains(uid)) list.Add(uid);   // exact: VaM's package index is too
            }
            return list;
        }

        JSONNode MountBatchOp(List<string> pkgs, JSONNode args, string requestId)
        {
            var sc = SuperController.singleton;
            string only = args["atom"].Value;
            if (!string.IsNullOrEmpty(only) && sc.GetAtomByUid(only) == null)
                return Err("item_missing", "no atom '" + only + "' in the scene");

            float timeout = Mathf.Min(60f, MountBatchPerPackageSec * Mathf.Max(1, pkgs.Count));
            if (args["timeout"] != null && args["timeout"].Value != "")
                timeout = Mathf.Max(0.5f, Mathf.Min(60f, args["timeout"].AsFloat));

            // SINGLE-FLIGHT for every package, checked before ANY claim: a half-claimed batch would
            // lock packages it then never mounts.
            for (int i = 0; i < pkgs.Count; i++)
                if (MountLaneBusy(pkgs[i]))
                    return Err("queue_full",
                        "a mount of '" + pkgs[i] + "' is already running; wait for it and retry");

            var reply = new AsyncReply(this, requestId);
            _pendingReplies.Add(reply);
            for (int i = 0; i < pkgs.Count; i++) _mountsInFlight[LaneKey(pkgs[i])] = Time.frameCount;
            Coroutine started = null;
            try
            {
                started = StartCoroutine(MountBatchCo(reply, pkgs, only, timeout,
                                                      _Truthy(args["enable"])));
            }
            catch (Exception e)
            {
                Logger.LogError("[vam-mcp] mount_package batch failed to start: " + e.Message);
            }
            if (started == null && !reply.Sent)
            {
                _pendingReplies.Remove(reply);
                for (int i = 0; i < pkgs.Count; i++) _mountsInFlight.Remove(LaneKey(pkgs[i]));
                return Err("internal", "could not be started (plugin host inactive)");
            }
            return AsyncPending;
        }

        /// <summary>With enable:true, the user-disabled packages first (their Enable refreshes the
        /// index); otherwise the caller's order. Reads only the index (GetPackage), never an item
        /// catalog: an availability probe before a mount trips VPB's cooldown (B-06).</summary>
        static List<string> MountOrder(List<string> pkgs, bool enable)
        {
            if (!enable) return new List<string>(pkgs);
            var first = new List<string>();
            var rest = new List<string>();
            for (int i = 0; i < pkgs.Count; i++)
            {
                VarPackage vp = GetPackageSafe(pkgs[i]);
                bool userDisabled = false;
                try { userDisabled = vp != null && !vp.Enabled && UserDisabledMarkerExists(vp); }
                catch (Exception) { }
                (userDisabled ? first : rest).Add(pkgs[i]);
            }
            first.AddRange(rest);
            return first;
        }

        IEnumerator MountBatchCo(AsyncReply reply, List<string> pkgs, string only, float timeout,
                                 bool enable)
        {
            try
            {
                var content = new JSONClass();
                var rows = new JSONArray();
                float t0 = Time.realtimeSinceStartup;
                List<string> order = MountOrder(pkgs, enable);

                for (int i = 0; i < order.Count; i++)
                {
                    string asked = order[i];
                    // Review M6: '.latest' / '.minN' is the version a scene load would use (the
                    // group's newest ENABLED one), not GetPackage's newest-even-if-disabled.
                    string pkg = MountPackageFor(asked + ":/x");
                    if (string.IsNullOrEmpty(pkg)) pkg = asked;
                    var row = new JSONClass();
                    row["package"] = pkg;
                    if (pkg != asked) row["requested"] = asked;
                    rows.Add(row);
                    float remaining = timeout - (Time.realtimeSinceStartup - t0);
                    if (remaining <= 0f)
                    {
                        row["status"] = "not_attempted";
                        row["detail"] = "the batch's timeout (" + timeout + " s) ran out before this "
                            + "package; raise 'timeout' or mount it on its own";
                        continue;
                    }
                    var failures = new List<string>();
                    // A user-disabled package without enable:true is THEIR decision, said at once:
                    // the single mount would poll it out, and here that would spend the whole
                    // batch's deadline on a package that cannot mount.
                    VarPackage pre = GetPackageSafe(pkg);
                    bool userDisabled = false;
                    try { userDisabled = pre != null && !pre.Enabled && UserDisabledMarkerExists(pre); }
                    catch (Exception) { }
                    if (userDisabled && !enable)
                    {
                        row["status"] = "user_disabled";
                        row["userDisabled"].AsBool = true;
                        var why = new JSONArray();
                        why.Add(new JSONData("package '" + pkg + "' is DISABLED BY THE USER (a "
                            + "'.disabled' marker sits next to the .var). To use it, resend with "
                            + "enable: true (it enables the package as VaM's own Enable does, removing "
                            + "the marker for good), or enable it in VaM."));
                        row["failures"] = why;
                        continue;
                    }
                    var outcome = new MountOutcome { EnableUserDisabled = enable, FailFastIfUnknown = true };
                    // Review I4: each package gets its SHARE of what is left (at least the single
                    // mount's 8 s), so one package whose entries never appear cannot starve the rest.
                    int left = order.Count - i;
                    float share = Mathf.Min(remaining, Mathf.Max(MountTimeoutSec, remaining / left));
                    yield return StartCoroutine(MountCoreCo(pkg, only, share, null, false, row,
                                                            failures, outcome, false, false));
                    row["status"] = outcome.NotFound ? "not_installed"
                        : (outcome.Resolved ? "mounted"
                           : (outcome.TimedOut ? "timed_out" : "not_found"));
                    var failed = new JSONArray();
                    for (int f = 0; f < failures.Count; f++) failed.Add(new JSONData(failures[f]));
                    row["failures"] = failed;
                }

                // ONE rebuild, after the last mount (B-07, B-08): the Persons' catalogs learn every
                // newly indexed item at once.
                var sc = SuperController.singleton;
                var persons = new JSONArray();
                var resyncFailures = new List<string>();
                if (sc != null)
                {
                    foreach (Atom a in sc.GetAtoms())
                    {
                        if (a == null || a.type != "Person") continue;
                        if (!string.IsNullOrEmpty(only) && a.uid != only) continue;
                        DAZCharacterSelector dcs = null;
                        try { dcs = a.GetStorableByID("geometry") as DAZCharacterSelector; }
                        catch (Exception) { }
                        if (dcs != null) persons.Add(ResyncPerson(a, dcs, resyncFailures));
                    }
                }
                for (int i = 0; i < MountResyncFrames; i++) yield return new WaitForEndOfFrame();

                // RE-READ every mounted package now that the whole batch has run.
                int mounted = 0, dropped = 0, failedCount = 0;
                bool retryable = false;
                for (int i = 0; i < rows.Count; i++)
                {
                    JSONNode row = rows[i];
                    string st = row["status"].Value;
                    if (st != "mounted")
                    {
                        failedCount++;
                        // Out of time is worth retrying (alone, or with a bigger timeout); a
                        // package that is not installed or that the user disabled is not.
                        if (st == "not_attempted" || st == "timed_out") retryable = true;
                        continue;
                    }
                    int entries = PackageEntryCount(GetPackageSafe(row["package"].Value));
                    row["entryCountAtEnd"].AsInt = entries;
                    row["usableAtEnd"].AsBool = entries > 0;
                    if (entries > 0) { mounted++; continue; }
                    row["status"] = "dropped";
                    row["detail"] = "it mounted, then lost its file entries before the batch ended "
                        + "(a later mount or refresh unregistered it); mount it again, or wear the "
                        + "item, which mounts its own package";
                    dropped++;
                }

                content["packages"] = rows;
                content["requested"].AsInt = pkgs.Count;
                content["mounted"].AsInt = mounted;
                content["dropped"].AsInt = dropped;
                content["failed"].AsInt = failedCount;
                content["persons"] = persons;
                content["personCount"].AsInt = persons.Count;
                var rf = new JSONArray();
                for (int i = 0; i < resyncFailures.Count; i++) rf.Add(new JSONData(resyncFailures[i]));
                content["resyncFailures"] = rf;
                content["waitedSec"].AsFloat = Time.realtimeSinceStartup - t0;
                bool all = mounted == pkgs.Count && resyncFailures.Count == 0;
                content["complete"].AsBool = all;
                content["status"] = pkgs.Count == 0
                    ? (resyncFailures.Count == 0 ? "resynced" : "partial")
                    : (mounted == 0 ? "not_found" : (all ? "mounted" : "partial"));
                content["scope"] = "package-level: entryCount and usableAtEnd say the package's "
                    + "files are indexed, NOT that an item is usable; wear an item (or mount one "
                    + "package with verifyItem) for an item-level answer";
                content["retryable"].AsBool = retryable;
                if (pkgs.Count > 0 && mounted == 0)
                {
                    reply.Send(Err("item_missing",
                        "none of the " + pkgs.Count + " packages became resolvable",
                        content));
                    yield break;
                }
                reply.Send(Ok(content));
            }
            finally
            {
                for (int i = 0; i < pkgs.Count; i++) _mountsInFlight.Remove(LaneKey(pkgs[i]));
                reply.Send(Err("internal", "the batch ended without producing a result"));
            }
        }
    }
}
