// SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
// vam-mcp P3-03: mount a package's content on demand, live, without a scene reload.
//
// WHY THIS IS ITS OWN OP. VaM builds a package's file index ONCE, at startup, from AddonPackages.
// Content that is disabled or relocated (VPB moves non-whitelisted packages to an AllPackages store
// OUTSIDE AddonPackages) is therefore absent from that index, and every downstream capability --
// clothing/hair (P3-06), morphs (P3-13), looks (P3-05) -- fails the same way: the item is listed as
// "missing" and the apply SILENTLY DROPS. Mounting is the shared substrate, so it is built and
// proven once here rather than re-derived inside each consumer.
//
// THE BACKLOG TEXT FOR THIS TASK WAS WRONG, and the correction is the whole design. It said to
// "route the refresh through VPB's coalesced-refresh singleton". That was the sibling's FIRST
// theory (2026-07-13) and its own live work disproved it a day later; the shipped sibling code now
// carries an explicit "Do NOT call FileManager.Refresh()" comment. Re-derived here from IL rather
// than taken on trust -- MVR.FileManagement.FileManager::Refresh():
//
//     ...GetDirectories(packageFolder, "*.var") / GetFiles(packageFolder, "*.var")   <- AddonPackages ONLY
//     ...foreach (VarPackage vp in packagesByPath.Values)
//            if (!scannedPaths.Contains(vp.Path)) toRemove.Add(vp)
//     ...foreach (vp in toRemove) FileManager::UnregisterPackage(vp)
//
// So Refresh() UNREGISTERS every package whose Path is not inside AddonPackages -- which is exactly
// what an on-demand mount is. Calling it after mounting undoes the mount. Routing it through VPB's
// coalescer does not help either: that wrapper's only job is to run the SAME Refresh() when one is
// pending. There is no "refresh" step in a NO-RELOAD LIVE MOUNT; there is a register step and a
// catalog re-sync step, and this op does those two.
//
// That scoping is deliberate and Refresh() is NOT categorically forbidden in this codebase: the
// sibling's var-enable / content-refresh ops call it on purpose, because they exist for the
// enable-now-then-RELOAD-the-scene flow where a rescan of AddonPackages ahead of the reload is the
// point. The rule is "not while something is mounted outside AddonPackages", not "never".
//
// THE MOUNT, in order:
//   1. VPB on-demand register, when VPB is loaded. It is the only thing that can pull a package
//      VaM has never seen into the process (it hooks the scan filter). Returns the resolved .var
//      path; a null return is NOT failure -- it also means "already known" or "on cooldown".
//   2. VarPackage.Enabled = true. Registration alone does not make FileManager RESOLVE paths inside
//      the package.
//   3. Verify by the INDEX, not by a flag: FileEntries.Count. VaM populates a package's FileEntries
//      only inside RegisterPackage(path), and only while it is Enabled at that instant, so a
//      package that was registered while disabled is registered-but-EMPTY and every lookup inside
//      it misses. `Enabled == true` says nothing about this; the entry count is the ground truth.
//   4. Recovery when the count is 0: UnregisterPackage then reflection-RegisterPackage(path) to
//      re-add it FRESH while enabled, so its entries actually land in the index. RegisterPackage's
//      duplicate-uid guard is why the unregister has to come first. This is also the whole mount
//      path when VPB is absent.
//   5. Re-sync the per-Person catalogs. Each content type keeps its OWN in-memory list built at
//      startup; a newly-indexed file is not addressable until those are rebuilt.
//
// Keep ASCII, Mono-2.0/.NET-3.5, C#5.
using System;
using System.Collections;
using System.Collections.Generic;
using System.Reflection;
using MVR.FileManagement;
using SimpleJSON;
using UnityEngine;

namespace VamMcp
{
    public partial class VamMcpBridge
    {
        // Frames to let VPB's register settle before reading the index. VPB mounts a fresh package
        // by path through a Harmony scan-filter hook, which is not complete when the call returns.
        const int MountSettleFrames = 3;

        // Frames between the catalog re-sync and the final read-back, so a rebuild that schedules
        // work for the next frame has landed before the op reports what it sees.
        const int MountResyncFrames = 2;

        // How long to keep POLLING for the index to populate. The mount is ASYNC -- VPB registers a
        // fresh package through a Harmony scan-filter hook that is not finished when the call
        // returns -- so a fixed frame count is a race the op loses under load, reporting "not
        // found" for a package that would have arrived a moment later. The sibling's proven
        // add-content path polls to a caller-overridable 8s deadline for exactly this reason;
        // dropping that was the shape of a real bug, not a simplification.
        const float MountTimeoutSec = 8f;

        // In-flight package uids -> the frame the claim was taken. See the single-flight comment in
        // MountPackageOp.
        //
        // SELF-HEALING, and the reason is not hypothetical. CaptureOps added exactly this for its
        // capture lane because "Unity does not reliably Dispose an abandoned coroutine's iterator",
        // so a coroutine parked on a yield when its MonoBehaviour is destroyed may never run its
        // finally. This file's own comment cites CaptureOps as precedent -- and the first cut then
        // ported only half of it, leaving a bare set whose claim could survive forever and lock a
        // package out of wear_item AND mount_package for the rest of the session, with retrying
        // useless because nothing would ever clear it (security review).
        readonly Dictionary<string, int> _mountsInFlight = new Dictionary<string, int>();

        // A claim older than this is presumed abandoned. Generous: a real mount plus a heavy mesh
        // load can legitimately take a minute, and reclaiming a LIVE claim would reintroduce the
        // race the lane exists to prevent.
        const int MountClaimMaxFrames = 60 * 180;   // ~3 minutes at 60fps

        // True if the package is genuinely busy. A stale claim is reclaimed loudly rather than
        // silently, so a wedge shows up in the log instead of looking like ordinary contention.
        bool MountLaneBusy(string pkg)
        {
            int since;
            if (!_mountsInFlight.TryGetValue(LaneKey(pkg), out since)) return false;
            if (Time.frameCount - since <= MountClaimMaxFrames) return true;
            Logger.LogWarning("[vam-mcp] reclaiming a stale mount claim for '" + pkg
                + "' (held " + (Time.frameCount - since) + " frames; the owning coroutine was "
                + "probably abandoned)");
            _mountsInFlight.Remove(LaneKey(pkg));
            return false;
        }

        static MethodInfo _fmRegisterByPath;
        static bool _fmRegisterByPathResolved;

        // FileManager.RegisterPackage(string) is NON-public (VaM-internal), so it is called by
        // reflection -- the same way VPB reaches it. Resolved once and cached; a null result means
        // this VaM build renamed it, which is reported rather than silently skipped.
        static MethodInfo FileManagerRegisterByPath()
        {
            if (!_fmRegisterByPathResolved)
            {
                _fmRegisterByPathResolved = true;
                // The name stays on THIS line as a literal: source_lint's reflection exemption is
                // line-based and keyed to the literal, so splitting it would (correctly) be read
                // as an unreviewed dynamic lookup and fail the build.
                _fmRegisterByPath = typeof(FileManager).GetMethod("RegisterPackage",
                    BindingFlags.Static | BindingFlags.Public | BindingFlags.NonPublic,
                    null, new Type[] { typeof(string) }, null);
            }
            return _fmRegisterByPath;
        }

        // VPB's on-demand registration, reached by reflection because VPB is a THIRD-PARTY assembly
        // that may not be installed -- a hard reference would not load without it.
        //
        // SEAM: virtual so the unit tier can stand in for a VPB that is present, absent, or returns
        // null, none of which can be simulated in-process (a type cannot be un-loaded). This is the
        // second seam in the plugin, after RespondTo, and it is declared rather than hidden: the
        // reflection body below is LIVE-ONLY code that no unit test executes, so the live run must
        // show usedVpb=true or this path is unproven.
        internal virtual string VpbRegisterOnDemand(string packageUid, out string note)
        {
            note = null;
            Type loader = FindVpbLoaderType();
            if (loader == null) { note = "VPB not loaded"; return null; }
            return VpbRegisterWith(loader, packageUid, out note);
        }

        // P8-11 (a): VPB's register grew a third flag. Current VPB (gicstin/VPB, VamOnDemandLoader.cs):
        //   TryRegisterPackageOnDemand(string uid, bool persistUidOverride = false,
        //                              bool bypassStartupDefer = false)
        // Live 2026-10-15 the bridge asked only for (string,bool), found nothing, and so never called
        // VPB at all ("not found" in every mount reply). The current overload is tried first; the old
        // one stays for an older VPB.
        //  * persistUidOverride is FALSE (review I1): true makes VPB AddUidOverride + Save -- the uid is
        //    written into the user's scan_whitelist.json for good, a permanent change to their install
        //    on every mount. VPB itself passes true only for script entry paths; false still adds the
        //    session's temporary override, which is all a mount needs. (The ClaudeBridge sibling's
        //    `true` was a misreading carried over.)
        //  * bypassStartupDefer is FALSE -- VPB's own default -- so its deferral policy (startup, and a
        //    startup preset bootstrap) still governs.
        // The loader is a PARAMETER so a test can hand it a fake without one named
        // VPB.VamOnDemandLoader leaking into every other mount test.
        internal static string VpbRegisterWith(Type loader, string packageUid, out string note)
        {
            note = null;
            BindingFlags flags = BindingFlags.Public | BindingFlags.Static;
            MethodInfo reg = loader.GetMethod("TryRegisterPackageOnDemand", flags,
                null, new Type[] { typeof(string), typeof(bool), typeof(bool) }, null);
            object[] callArgs = new object[] { packageUid, false, false };
            if (reg == null)
            {
                reg = loader.GetMethod("TryRegisterPackageOnDemand", flags,
                    null, new Type[] { typeof(string), typeof(bool) }, null);
                callArgs = new object[] { packageUid, false };
            }
            if (reg == null)
            {
                note = "VPB loaded but neither TryRegisterPackageOnDemand(string,bool,bool) nor "
                    + "(string,bool) was found";
                return null;
            }
            string path;
            try { path = reg.Invoke(null, callArgs) as string; }
            catch (Exception e) { note = "VPB register threw: " + e.Message; return null; }
            // Null is VPB DECLINING, not VPB absent: the package is already registered, deferred, or
            // had a recent failure. Said so, because "usedVpb=false" alone reads like "never asked".
            if (path == null)
                note = "VPB was called (" + callArgs.Length + "-arg overload) and declined: already "
                    + "registered, deferred, or a recent failure";
            return path;
        }

        // P3-29: VPB's DECLARED-DEPENDENCY activation was WITHDRAWN, and the reason is worth
        // keeping so it is not rebuilt. It reached VPB correctly -- detection works, the method
        // lookup resolved against the installed 0.31.1.0 -- and returned true while nothing
        // observable changed, twice, the second time with the per-Person catalog re-sync
        // demonstrably run. The control settled it: core mount_package made the SAME item
        // addressable in the same install. So the wrapper could not confirm its own effect, and
        // core already does the job. That is NOT a claim VPB is broken -- what its
        // Ensure...ForParent does remains UNEXPLAINED. Withdrawing it also removed a reflection
        // allowlist entry, which shrinks a security gate.
        // Detection (FindVpbLoaderType, reported by ping) STAYS: read-only and live-proven.

        // Find VPB's on-demand loader among the loaded assemblies.
        //
        // NO PARAMETER, deliberately. This began as FindLoadedType(string) and the type name was a
        // variable at the lookup -- which source_lint could not distinguish from a caller-supplied
        // one, and (once the gate was extended to see named lookups at all) correctly rejected.
        // Inlining the single constant makes the guarantee structural rather than a comment asking
        // future callers to behave: there is no argument through which a name could arrive.
        static Type FindVpbLoaderType()
        {
            try
            {
                Assembly[] asms = AppDomain.CurrentDomain.GetAssemblies();
                for (int i = 0; i < asms.Length; i++)
                {
                    Type t = null;
                    try { t = asms[i].GetType("VPB.VamOnDemandLoader", false); }
                    catch (Exception) { continue; }
                    if (t != null) return t;
                }
            }
            catch (Exception) { }
            return null;
        }

        // How many file entries the index holds for this package. This -- not Enabled, not "the
        // register call returned" -- is what decides whether content inside the package resolves.
        static int PackageEntryCount(VarPackage vp)
        {
            try { return vp == null || vp.FileEntries == null ? 0 : vp.FileEntries.Count; }
            catch (Exception) { return 0; }
        }

        // B1 (smoke review 2026-11-16, measured live): does the package's OWN file list hold the
        // item's file? true / false, or null when it cannot say. VaM builds FileEntries from the
        // .var itself (IL: VarFileEntry..ctor, VarPackage.Scan), so for a registered package with
        // entries this is the package's real content -- complete even in the VPB pre-registered
        // case the recovery exists for, where only the GLOBAL index lags.
        //
        // It answers false ONLY when it can be sure, because false ends the recovery; anything it
        // cannot judge is null and keeps the proven path (bridge review 2026-11-16):
        //   - an item addressed to ANOTHER package (package and verifyItem are separate arguments);
        //   - an identity that is not a file path (a registered uid like "Creator:Heels");
        //   - an UNPACKED package (IsSimulated: scanned once with Directory.GetFiles) or a .var
        //     changed on disk since its scan -- the list may be stale, and only the re-register
        //     the recovery does would rescan it;
        //   - a list that is missing or throws.
        // It is exactly as strict as the resolver it guards: the WHOLE RELATIVE PATH decides, as
        // FindDynamicItem never takes a same-named file at another path for the item (perf
        // validation of d60e35bb). Matching ignores case, and backslashes (VaM keeps the raw zip
        // entry name). A '.latest'/'.minN' address is resolved as scene load resolves it first.
        static bool? PackageListsPath(VarPackage vp, string item)
        {
            if (vp == null || string.IsNullOrEmpty(item)) return null;
            try
            {
                item = ConcretePackageRef(item);
                int sep = item.IndexOf(":/");
                if (sep >= 0)
                {
                    VarPackage named = GetPackageSafe(item.Substring(0, sep));
                    if (named == null || !ReferenceEquals(named, vp)) return null;
                }
                string inner = (sep >= 0 ? item.Substring(sep + 2) : item).Replace('\\', '/')
                    .TrimStart('/');
                int slash = inner.LastIndexOf('/');
                string file = slash >= 0 ? inner.Substring(slash + 1) : inner;
                if (slash < 0 || file.IndexOf('.') <= 0) return null;   // not a file path
                if (vp.IsSimulated) return null;
                string varPath = vp.Path;
                if (!string.IsNullOrEmpty(varPath) && System.IO.File.Exists(varPath)
                    && System.IO.File.GetLastWriteTime(varPath) != vp.LastWriteTime)
                    return null;
                if (vp.FileEntries == null) return null;
                bool anyKnown = false;
                foreach (VarFileEntry e in vp.FileEntries)
                {
                    string path = e == null ? null : e.InternalSlashPath;
                    if (string.IsNullOrEmpty(path)) continue;
                    anyKnown = true;
                    path = path.Replace('\\', '/').TrimStart('/');
                    // The RELATIVE PATH decides, as the resolver does (perf validation of d60e35bb):
                    // a same-named file in another folder is not the item, so a package that holds
                    // only that is a package that lacks the item.
                    if (string.Equals(path, inner, StringComparison.OrdinalIgnoreCase))
                        return true;
                }
                return anyKnown ? (bool?)false : null;
            }
            catch (Exception) { return null; }
        }

        // uid -> the .var path VaM itself last reported for it.
        //
        // WHY THIS EXISTS, measured rather than guessed. The recovery can only re-register a package
        // if it knows the file to register, and it had exactly two sources: the still-registered
        // VarPackage, and whatever VPB returned. Both vanish together. Once a package is
        // unregistered, `GetPackage` gives null AND VPB returns null (it reports null for a package
        // it considers already known), so the recovery failed with "no .var path known" and the item
        // could never be worn again for the rest of the session -- 3 of 3 trials after the first.
        //
        // Remembering the path the moment VaM hands it to us costs nothing and survives the
        // unregistration. It invents no filesystem search: the only paths in here are ones VaM
        // itself reported.
        static readonly Dictionary<string, string> _knownVarPaths = new Dictionary<string, string>();

        static VarPackage GetPackageSafe(string uid)
        {
            try
            {
                VarPackage vp = FileManager.GetPackage(uid);
                if (vp != null)
                {
                    try
                    {
                        if (!string.IsNullOrEmpty(vp.Path)) _knownVarPaths[uid] = vp.Path;
                    }
                    catch (Exception) { }
                }
                return vp;
            }
            catch (Exception) { return null; }
        }

        // The last .var path VaM reported for this uid, or null. The recovery's third source.
        static string RememberedVarPath(string uid)
        {
            string path;
            return uid != null && _knownVarPaths.TryGetValue(uid, out path) ? path : null;
        }

        // ---- P3-25: DELAYED-FIRE package unregister (TEST FIXTURE, flag-gated) -----------------
        //
        // WHAT IT IS FOR. `wear_item` holds an item for a few seconds and RETRIES if the catalog
        // drops it mid-hold. The re-mount half is live-proven (P3-16 wore two needsMount items) and
        // the detection half is offline-proven, but the two COMBINED -- a real drop noticed and
        // recovered inside one call -- has never run against real VaM, because four live sessions
        // produced zero spontaneous drops. An untested rescue path is a rescue path that may not
        // work, and this is the rescue for the failure that made P3-06 flaky for five runs.
        //
        // WHY DELAYED-FIRE IS THE WHOLE DESIGN. The op queue holds the single VaM lane for the
        // duration of an op (one worker, `asyncio.wait_for(waiter.work())`), so a second hub op
        // CANNOT interleave with `wear_item`'s hold. That is correct and stays. The unregister
        // therefore does not come from the hub at all: this op ACKS IMMEDIATELY and the plugin's own
        // coroutine drops the package `afterSec` later, while `wear_item` is mid-hold. The serial
        // lane is untouched.
        //
        // GATED OFF BY DEFAULT, AND NEVER AN MCP TOOL. `freeze` set that precedent. It is reachable
        // only from a driver over the bridge, and only when the operator sets
        // `testing.allowUnregisterPackage = true` in the BepInEx config. It BREAKS VaM's package
        // index on purpose; nothing an agent is handed should be able to do that.
        //
        // IT ADDS NO NEW POWER: this file already calls FileManager.UnregisterPackage at the
        // re-register recovery above, and both it and GetPackage are PUBLIC VaM API -- no
        // reflection, so no source_lint exemption.
        //
        // IT IS NOT A MEMORY FEATURE AND MUST NEVER BE SOLD AS ONE. UnregisterPackage's IL is pure
        // index bookkeeping: it removes the package from packagesByUid/packagesByPath/
        // enabledPackages and its group, then walks FileEntries removing each from the three
        // file-entry dictionaries. No stream disposal, no Resources.UnloadUnusedAssets, nothing
        // touching Unity assets. It frees FileEntry objects and dictionary slots -- a few hundred KB
        // even for a 1517-file package -- against 8K skin textures at ~256MB each. Publishing it as
        // a tool would invite an agent to reach for it expecting memory relief, get none, and break
        // a live scene still using the package.
        JSONNode UnregisterPackageOp(JSONNode args)
        {
            if (!AllowUnregisterPackage)
                return Err("permission_denied",
                    "this op is a TEST FIXTURE and is disabled. It breaks VaM's package "
                    + "index on purpose. Set testing.allowUnregisterPackage=true in the BepInEx "
                    + "config to enable it; it is never exposed as an MCP tool.");

            string uid = args != null && args["package"] != null ? args["package"].Value : null;
            if (string.IsNullOrEmpty(uid))
                return Err("bad_request", "name a 'package'");

            float afterSec = 0f;
            if (args != null && args["afterSec"] != null)
            {
                float parsed;
                if (float.TryParse(args["afterSec"].Value, out parsed)) afterSec = parsed;
            }
            if (afterSec < 0f) afterSec = 0f;
            if (afterSec > UnregisterMaxDelaySec) afterSec = UnregisterMaxDelaySec;

            // ACK NOW. The caller is about to issue the op this is meant to interfere with, so
            // blocking here would defeat the entire point.
            var content = new JSONClass();
            content["package"] = uid;
            content["afterSec"].AsFloat = afterSec;
            content["scheduled"].AsBool = true;
            string atomUid = args != null && args["atom"] != null ? args["atom"].Value : null;
            content["atom"] = atomUid ?? "";
            content["scheduledMeans"] =
                "The drop fires from the PLUGIN's own coroutine, not from the hub, so it can land "
                + "while a serial op is mid-flight. It also REBUILDS the Person catalogs, because "
                + "unregistering alone leaves an already-applied item active and the drop invisible "
                + "to wear_item's hold. Read the effect with package_status. Omit 'atom' to rebuild "
                + "every Person.";
            StartCoroutine(UnregisterAfterCo(uid, afterSec, atomUid));
            return Ok(content);
        }

        //: Refuses to sit on a scheduled drop forever. A fixture that can wait for ten minutes
        //: is a fixture that fires during unrelated work and looks like a spontaneous VaM fault.
        const float UnregisterMaxDelaySec = 30f;

        //: Set by the last delayed unregister to run, so a driver (and the unit tier) can confirm
        //: the drop actually happened rather than inferring it from the ack.
        internal string _lastUnregisterResult;

        /// <summary>
        /// Rebuild the dynamic-item catalogs so an index change becomes visible to the catalog.
        /// </summary>
        /// <remarks>
        /// Scoped to one atom when <paramref name="only"/> is set, because a fixture that rebuilds
        /// every Person in the scene does more than the test asked and makes the result harder to
        /// attribute. Returns how many were rebuilt so the caller can report it rather than assume.
        /// </remarks>
        int ResyncAfterUnregister(string only)
        {
            var sc = SuperController.singleton;
            if (sc == null) return 0;
            int n = 0;
            var failures = new List<string>();
            foreach (Atom a in sc.GetAtoms())
            {
                if (a == null || a.type != "Person") continue;
                if (!string.IsNullOrEmpty(only) && a.uid != only) continue;
                DAZCharacterSelector dcs = null;
                try { dcs = a.GetStorableByID("geometry") as DAZCharacterSelector; }
                catch (Exception) { }
                if (dcs == null) continue;
                ResyncPerson(a, dcs, failures);
                n++;
            }
            return n;
        }

        IEnumerator UnregisterAfterCo(string uid, float afterSec, string atomUid)
        {
            float t0 = Time.realtimeSinceStartup;
            while (Time.realtimeSinceStartup - t0 < afterSec)
                yield return null;

            string result;
            try
            {
                VarPackage vp = GetPackageSafe(uid);
                if (vp == null)
                {
                    result = "not-registered";
                }
                else
                {
                    FileManager.UnregisterPackage(vp);
                    // VERIFY BY EFFECT: an unregister that did not take is worse than one that never
                    // ran, because the test it is staging would then silently prove nothing.
                    result = GetPackageSafe(uid) == null ? "unregistered" : "still-registered";
                }
            }
            catch (Exception e)
            {
                result = "error: " + e.Message;
            }

            // AND PROPAGATE IT INTO THE LAYER THE TEST ACTUALLY WATCHES.
            //
            // MEASURED 2026-07-31, 8 live trials: unregistering alone staged NOTHING.
            // `package_status` showed `resolved` going true -> false across the wear, so the drop
            // really fired mid-op -- and `wear_item` reported `droppedAfterApply=false` every single
            // time. The reason is a LAYER MISMATCH: the hold's re-verification watches the PERSON'S
            // CATALOG (WornAccordingToCatalog / ItemObjectActive + sub-storables), while
            // UnregisterPackage only removes the package from FileManager's INDEX. An item that is
            // already applied stays active, so the hold keeps passing.
            //
            // Rebuilding the catalog is what makes the index change VISIBLE to the catalog -- the
            // same reason MountPackageOp rebuilds it INSIDE its retry rather than after. Reusing
            // ResyncPerson rather than hand-rolling a second rebuild keeps the two paths honest
            // about the same failure modes.
            int resynced = ResyncAfterUnregister(atomUid);
            _lastUnregisterResult = uid + " -> " + result + " (catalogs resynced: " + resynced + ")";
            Log("unregister_package " + _lastUnregisterResult);
        }

        // ---- P2-07: does VaM RESOLVE this package? ---------------------------------------------
        //
        // WHY A COUNT WAS THE WRONG QUESTION. P2-07's acceptance asks that an install "registers
        // with a single batched refresh", and the live run graded that by the change in registered
        // package count -- which measured ZERO. Root cause, measured 2026-07-30: **144 packages
        // REGISTERED against 2251 .var files present in AddonPackages**, because VPB replaces VaM's
        // eager registration with ON-DEMAND mounting ("[VPB OnDemand] Registering package on demand:
        // req=... path=AddonPackages/....var"). So a plain Refresh() legitimately registers nothing
        // new, and the "+1" describes a VANILLA VaM rather than a defect in the install lane.
        //
        // "Does VaM resolve this uid?" is true under EITHER registration model, so it is the
        // question the acceptance was actually reaching for.
        //
        // THIS ADDS NO POWER: `GetPackageSafe` already calls FileManager.GetPackage internally for
        // the mount-recovery path. This exposes that existing READ. It mutates nothing, which is why
        // it needs no confirmation gate.
        //
        // REGISTERED IS NOT USABLE, AND THE REPLY SAYS BOTH. A package registered while DISABLED is
        // registered-but-EMPTY -- FileEntries are built only while the VarPackage is Enabled at the
        // instant of registration -- and that is precisely the silent failure this codebase already
        // exists to catch. Reporting `resolved` alone would call that state a success.
        JSONNode PackageStatusOp(JSONNode args)
        {
            var content = new JSONClass();
            var rows = new JSONArray();

            var uids = new List<string>();
            JSONNode many = args != null ? args["packages"] : null;
            JSONArray arr = many as JSONArray;
            if (arr != null)
            {
                for (int i = 0; i < arr.Count; i++)
                {
                    string u = arr[i] != null ? arr[i].Value : null;
                    if (!string.IsNullOrEmpty(u)) uids.Add(u);
                }
            }
            string single = args != null && args["package"] != null ? args["package"].Value : null;
            if (!string.IsNullOrEmpty(single)) uids.Add(single);

            if (uids.Count == 0)
                return Err("bad_request", "name a 'package' or 'packages'");

            for (int i = 0; i < uids.Count; i++)
            {
                string uid = uids[i];
                var row = new JSONClass();
                row["package"] = uid;
                VarPackage vp = GetPackageSafe(uid);
                row["resolved"].AsBool = vp != null;
                int entries = 0;
                bool enabled = false;
                string path = "";
                if (vp != null)
                {
                    try { enabled = vp.Enabled; } catch (Exception) { }
                    try { path = vp.Path ?? ""; } catch (Exception) { }
                    try { entries = vp.FileEntries == null ? 0 : vp.FileEntries.Count; }
                    catch (Exception) { }
                }
                row["enabled"].AsBool = enabled;
                row["fileEntries"].AsInt = entries;
                row["usable"].AsBool = vp != null && entries > 0;
                row["path"] = path;
                rows.Add(row);
            }

            content["packages"] = rows;
            content["statusMeans"] =
                "'resolved' is FileManager.GetPackage(uid) != null -- VaM knows the package. "
                + "'usable' additionally requires file entries: a package registered while DISABLED "
                + "resolves but is EMPTY, and applying content from it silently drops. Read-only.";
            return Ok(content);
        }

        // Has the USER disabled this package?
        //
        // TIER-0 GUARD, and the reason it exists is not obvious from the assignment it guards.
        // `VarPackage.Enabled = true` looks like an in-memory flag and is not. IL:
        //
        //     if (_enabled == value) return;
        //     _enabled = value;  marker = Path + ".disabled";
        //     if (FileManager.FileExists(marker)) { if (_enabled) { FileManager.DeleteFile(marker);
        //                                                          FileManager.Refresh(); } }
        //     else                                { if (!_enabled) { FileManager.WriteAllText(...);
        //                                                          FileManager.Refresh(); } }
        //
        // So flipping it on a user-disabled package DELETES their marker file -- a permanent change
        // to their install, i.e. writing a user preference, which we do not do -- and calls
        // FileManager.Refresh(), the one call this whole op is designed never to trigger -- except
        // when the caller passes enable:true (refusal audit 6b), which does it on request and
        // reports every on-demand mount the refresh dropped (droppedMounts).
        //
        // Uses VaM's OWN FileExists with the same arguments as the setter, so this predicate and
        // VaM's branch cannot disagree about whether the marker is there.
        static List<VarPackage> RegisteredPackages()
        {
            try
            {
                List<VarPackage> pkgs = FileManager.GetPackages();
                return pkgs ?? new List<VarPackage>();
            }
            catch (Exception) { return new List<VarPackage>(); }
        }

        static bool UserDisabledMarkerExists(VarPackage vp)
        {
            if (vp == null) return false;
            try
            {
                string path = vp.Path;
                if (string.IsNullOrEmpty(path)) return false;
                return FileManager.FileExists(path + ".disabled", false, false);
            }
            catch (Exception) { return false; }
        }

        // Re-add an entry-less registration so its files land in the index. Returns the new entry
        // count.
        //
        // SAFETY, and where it lives: unregistering a package that other atoms are currently
        // resolving through would pull those files out from under a live scene. The caller
        // triggers this on an item-level MISS, which CAN happen with entries present (the VPB
        // pre-registered case -- see "RECOVERY IS GATED ON THE MISS" in MountCoreCo). What keeps
        // it from firing for nothing is B1 in the caller: when the package's own file list shows
        // it does not hold the item at all, no rebuild could produce it, so this is never called.
        // (The previous comment here said "this runs only when the entry count is already 0";
        // live evidence, 2026-11-16, showed it running at 57 entries for a path the package lacked.)
        int RebuildPackageEntries(string pkgUid, string knownVarPath, JSONClass report)
        {
            VarPackage vp = GetPackageSafe(pkgUid);
            MethodInfo reg = FileManagerRegisterByPath();
            if (reg == null)
            {
                report["recoveryError"] = "FileManager.RegisterPackage(string) not found on this VaM build";
                return 0;
            }

            // Prefer the registered package's own path; fall back to the path VPB resolved, which
            // still works if the registration was already dropped.
            string path = null;
            // WHICH SOURCE, not just which path. The P3-23 verification run could not tell whether
            // the remembered-path fix did any work or was simply never needed, because the report
            // named the path and not where it came from -- so a run that succeeded looked identical
            // whether the fix mattered or not. The three sources fail in different situations, and
            // the answer decides whether that fix is load-bearing.
            string pathSource = null;
            try { if (vp != null) path = vp.Path; }
            catch (Exception) { }
            if (!string.IsNullOrEmpty(path)) pathSource = "registration";
            if (string.IsNullOrEmpty(path) && !string.IsNullOrEmpty(knownVarPath))
            {
                path = knownVarPath;
                pathSource = "vpb";
            }
            // THIRD SOURCE: what VaM told us earlier. Without it, an unregistered package whose VPB
            // lookup also returns null is unrecoverable for the session -- which is precisely what
            // was measured.
            if (string.IsNullOrEmpty(path))
            {
                path = RememberedVarPath(pkgUid);
                if (!string.IsNullOrEmpty(path)) pathSource = "remembered";
            }
            if (!string.IsNullOrEmpty(pathSource)) report["recoveryPathSource"] = pathSource;
            if (string.IsNullOrEmpty(path))
            {
                report["recoveryError"] = "no .var path known for '" + pkgUid
                    + "' (not registered, and VPB resolved none)";
                return 0;
            }

            // DO NOT UNREGISTER WHAT WE CANNOT PUT BACK. Measured live: after an unregister whose
            // re-register later failed, the package became unmountable for the rest of the session
            // -- VPB stops handing back a path for a uid it considers already known, so a retry has
            // nothing to register FROM. Unregistering is only safe once the file is known to exist.
            bool onDisk;
            try { onDisk = FileManager.FileExists(path, false, false); }
            catch (Exception) { onDisk = false; }
            if (!onDisk)
            {
                report["recoveryError"] = "not rebuilding: '" + path + "' is not readable, so the "
                    + "registration could not be restored if the re-register failed";
                return PackageEntryCount(vp);
            }

            try
            {
                if (vp != null) FileManager.UnregisterPackage(vp);   // clear the dup-uid guard
                VarPackage fresh = reg.Invoke(null, new object[] { path }) as VarPackage;
                if (fresh == null)
                {
                    // PUT IT BACK. Leaving the package unregistered is worse than never having
                    // touched it: it stays unusable until VaM restarts.
                    string restoreErr = null;
                    try { fresh = reg.Invoke(null, new object[] { path }) as VarPackage; }
                    catch (Exception re) { restoreErr = re.Message; }
                    report["recoveryError"] = "RegisterPackage returned null for '" + path + "'"
                        + (fresh != null
                            ? " (the original registration was restored)"
                            : "; THE PACKAGE IS NOW UNREGISTERED and will stay so until VaM restarts"
                              + (restoreErr != null ? " (" + restoreErr + ")" : ""));
                    report["registrationRestored"].AsBool = fresh != null;
                }
                // Same Tier-0 guard as the enable path above: never delete a user's .disabled marker.
                if (fresh != null && !fresh.Enabled && !UserDisabledMarkerExists(fresh))
                {
                    fresh.Enabled = true;
                    fresh.forceRefresh = true;
                }
                int n = PackageEntryCount(fresh);
                // P05-4 (k): what the fresh registration held AT THE INSTANT of re-registering. Often
                // 0 in real VaM -- it fills a new registration over several frames (coalesced
                // refresh) -- so `recovered` is judged after the mount's wait loop, not here.
                report["entriesAtReregister"].AsInt = n;
                report["recoveryPath"] = path;
                return n;
            }
            catch (Exception e)
            {
                report["recoveryError"] = e.Message;
                return 0;
            }
        }

        // Does this catalog item come from the requested package? VaM records the owning package on
        // the item, and the addressed path carries it too, so this is checkable rather than assumed.
        // An empty prefix means the caller gave no package half, and then no fallback is allowed.
        static bool SamePackage(DAZDynamicItem di, string pkgPrefix)
        {
            if (string.IsNullOrEmpty(pkgPrefix)) return false;
            try
            {
                if (NormKey(di.packageUid) == pkgPrefix) return true;
                return NormKey(di.dynamicRuntimeLoadPath).StartsWith(pkgPrefix + ":/")
                    || NormKey(di.uid).StartsWith(pkgPrefix + ":/");
            }
            catch (Exception) { return false; }
        }

        // PATH identity: lowercase and unify slashes, but KEEP spaces -- a content folder can
        // legitimately be called "Long Skirt", and collapsing that would make two different paths
        // compare equal.
        static string NormKey(string s)
        {
            if (string.IsNullOrEmpty(s)) return "";
            return s.Replace('\\', '/').ToLowerInvariant();
        }

        // NAME identity, which is a DIFFERENT problem and needs a different normaliser: VaM builds a
        // storable id by concatenating an item's display name with a suffix, and it is inconsistent
        // about the separators -- both "Orpheaned:VTSS SuitMaterialSuit" (space kept) and
        // "BraStrapMaterial" (space dropped) occur. Stripping separators from BOTH sides matches
        // either form; keeping them matches only the first.
        //
        // This is the sibling's normaliser, and sharing the path one instead was a real bug: for any
        // item whose id drops the spaces, ItemSubStorables matched NOTHING, so the wear never
        // settled and a fully-rendered garment reported load_timeout. Single-word items still
        // worked, which is exactly the sort of partial pass a quick test does not catch.
        static string NormName(string s)
        {
            if (string.IsNullOrEmpty(s)) return "";
            return s.Replace(" ", "").Replace("_", "").Replace("-", "").ToLowerInvariant();
        }

        // A '.latest' (or '.minN') package address as the CONCRETE version a scene load uses.
        //
        // Live repro 2026-11-24: VaM's catalog only ever holds an item under its concrete package
        // uid ("Creator.Pack.3:/..."), and a scene that declares "Creator.Pack.latest:/..." was
        // compared as text, so every '.latest' item was unmatched -- reported missing even when VaM
        // had worn it, polled by repair until the budget ran out, refused by wear.
        //
        // The resolution is VaM's OWN, the one scene load makes (IL, 2026-11-24):
        // DAZCharacterSelector.RestoreFromJSON runs each declared id through FileManager.NormalizeID
        // -> NormalizeCommon, which turns ".latest" into the group's NewestENABLEDPackage and
        // ".minN" into the closest version. GetPackage would give NewestPackage, which is wrong
        // when the newest version is user-disabled (review I-1: a rollback leaves .2 worn while
        // .3 sits disabled). Only '.latest'/'.minN' addresses are resolved: NormalizeCommon also
        // remaps a concrete uid whose package is disabled, and an explicit concrete request keeps
        // meaning exactly that version. A package VaM does not know comes back unchanged.
        static string ConcretePackageRef(string item)
        {
            if (string.IsNullOrEmpty(item)) return item;
            int sep = item.IndexOf(":/");
            if (sep <= 0) return item;
            if (!IsFloatingRef(item)) return item;
            try
            {
                string normalized = FileManager.NormalizeID(item);
                return string.IsNullOrEmpty(normalized) ? item : normalized;
            }
            catch (Exception) { return item; }
        }

        // The single-flight lane's key (review M-7): one lane per package GROUP, so a '.latest'
        // request and a '.3' request of the same package serialise. A pure text transform, so the
        // claim and its release always compute the same key even if the newest version changes
        // in between. Serialising two versions of one group is merely cautious.
        static string LaneKey(string pkg)
        {
            if (string.IsNullOrEmpty(pkg)) return pkg;
            int first = pkg.IndexOf('.');
            if (first <= 0) return pkg;
            int second = pkg.IndexOf('.', first + 1);
            return second > first + 1 ? pkg.Substring(0, second) : pkg;
        }

        // THE REAL RESOLVER, ported from the sibling's live-proven add-content path.
        //
        // Why an entry count is not good enough, learned the hard way in live run 1: a package can
        // report 5-9 FileEntries and still contribute NOTHING to a Person's catalog, because
        // VarPackage.FileEntries is that package's OWN list while item lookup goes through VaM's
        // global file index. The only honest question is the item-level one -- did a DAZDynamicItem
        // for this content actually appear on this Person -- and that is what this answers.
        //
        // Matching is on the item's real identity fields rather than the path we were handed,
        // because VaM keys items by their REGISTERED uid, which for many items (notably hair) is a
        // creator-set metadata uid and not the file path at all.
        static DAZDynamicItem FindDynamicItem(DAZCharacterSelector dcs, bool hair, string item)
        {
            if (dcs == null || string.IsNullOrEmpty(item)) return null;
            DAZDynamicItem[] src;
            try { src = hair ? (DAZDynamicItem[])dcs.hairItems : (DAZDynamicItem[])dcs.clothingItems; }
            catch (Exception) { return null; }
            if (src == null) return null;
            string asWritten = item;
            item = ConcretePackageRef(item);
            // The declared RELATIVE path ("custom/.../x.vam"), or null for an identity that is not
            // a package path. Perf validation of d60e35bb: no item at another path is ever the
            // declared one -- the name-based fallback below matched v2's MOVED file and recovery
            // wore it beside the v1 item VaM had already put on.
            string want = InnerPathKey(asWritten);

            // (a) A '.latest'/'.minN' item worn under ANY version of its package at the SAME path
            // is the declared item: VaM's load can fall back to an older version that still has
            // the path, so '.latest' does not mean only the newest. Worn first, so a check never
            // calls it missing and a wear never puts a second copy on.
            //
            // Worn is worn for EVERY package-path address, concrete ones too (review of the fix,
            // finding 10): VaM's NormalizeCommon also swaps a concrete uid whose package is disabled
            // for the newest enabled one, and a check that calls that missing sends a recovery
            // after a second copy. When nothing is worn, ANOTHER version's item is only a candidate
            // for a floating ref or a concrete one whose package is unavailable -- an enabled
            // concrete version keeps meaning exactly that version. '.minN' never goes below N.
            DAZDynamicItem samePath = null;
            int samePathVersion = -1;
            int at = asWritten.IndexOf(":/");
            if (want != null && at > 0)
            {
                string groupDot = LaneKey(asWritten.Substring(0, at)) + ".";
                int minVersion = MinVersion(asWritten);
                bool widen = IsFloatingRef(asWritten) || PackageUnavailable(asWritten.Substring(0, at));
                for (int i = 0; i < src.Length; i++)
                {
                    DAZDynamicItem di = src[i];
                    if (di == null || !InGroup(di, groupDot)) continue;   // no allocation first
                    if (ItemPathKey(di) != want) continue;
                    int v = ItemVersion(di);
                    if (minVersion >= 0 && v < minVersion) continue;
                    if (ItemObjectActive(di)) return di;
                    if (widen && (samePath == null || v > samePathVersion)) { samePath = di; samePathVersion = v; }
                }
            }

            string file = item;
            int slash = file.LastIndexOf('/');
            if (slash >= 0) file = file.Substring(slash + 1);
            if (file.EndsWith(".vam")) file = file.Substring(0, file.Length - 4);
            string nf = NormKey(file);

            // The package half of the requested address, used to keep the filename fallback from
            // straying into another package.
            string pkgPrefix = "";
            int sep = item.IndexOf(":/");
            if (sep > 0) pkgPrefix = NormKey(item.Substring(0, sep));

            DAZDynamicItem fuzzy = null;
            for (int i = 0; i < src.Length; i++)
            {
                DAZDynamicItem di = src[i];
                if (di == null) continue;
                if (di.dynamicRuntimeLoadPath == item || di.uid == item
                    || di.internalUid == item || di.backupId == item)
                    return di;                                   // exact identity
                if (asWritten != item && (di.uid == asWritten || di.internalUid == asWritten
                    || di.backupId == asWritten || di.dynamicRuntimeLoadPath == asWritten))
                    return di;                                   // ...as the scene wrote it (M-5)
                if (fuzzy == null && nf.Length > 0 && SamePackage(di, pkgPrefix)
                    && (want == null || PathAllows(ItemPathKey(di), want)))
                {
                    // Filename tail only, only as a LAST resort, and ONLY within the SAME PACKAGE.
                    // Without the package check this reported a live false positive: an unrelated
                    // item matched on filename alone and a package with ZERO entries was declared
                    // mounted. A fallback that can match across packages is not a fallback, it is a
                    // second chance to be wrong. And never at ANOTHER relative path (perf
                    // validation of d60e35bb): a same-named file elsewhere is a stand-in, not the
                    // item -- it is reported missing instead of worn.
                    if (NormKey(di.dynamicRuntimeLoadPath).EndsWith("/" + nf + ".vam")
                        || NormKey(di.uid).EndsWith("/" + nf + ".vam")
                        || NormKey(di.internalUid) == nf)
                        fuzzy = di;
                }
            }
            return samePath ?? fuzzy;
        }

        // The name fallback may take an item only at the declared relative path, or one whose
        // identity is not a path at all (it says nothing about where its file lives).
        static bool PathAllows(string have, string want)
        {
            return have == null || have == want;
        }

        // Allocation-free group test (review issue 8): "creator.pack." against the item's package.
        static bool InGroup(DAZDynamicItem di, string groupDot)
        {
            try
            {
                string pkg = di.packageUid;
                if (!string.IsNullOrEmpty(pkg))
                    return pkg.StartsWith(groupDot, StringComparison.OrdinalIgnoreCase);
                string path = di.dynamicRuntimeLoadPath;
                return path != null && path.StartsWith(groupDot, StringComparison.OrdinalIgnoreCase);
            }
            catch (Exception) { return false; }
        }

        // N of a '.minN' address; -1 for any other.
        static int MinVersion(string address)
        {
            int sep = address.IndexOf(":/");
            if (sep <= 0) return -1;
            string pkg = address.Substring(0, sep);
            int dot = pkg.LastIndexOf('.');
            int n;
            if (dot < 0 || !pkg.Substring(dot + 1).StartsWith("min")) return -1;
            return int.TryParse(pkg.Substring(dot + 4), out n) ? n : -1;
        }

        // A concrete package VaM would NOT use as named: missing or disabled (NormalizeCommon then
        // falls back to the group's newest enabled version).
        static bool PackageUnavailable(string pkg)
        {
            VarPackage vp = GetPackageSafe(pkg);
            try { return vp == null || !vp.Enabled; }
            catch (Exception) { return true; }
        }

        // The package a wear or recovery of this address mounts: the version scene load resolves
        // a '.latest'/'.minN' to (newest ENABLED), not GetPackage's newest-even-if-disabled.
        static string MountPackageFor(string item)
        {
            string resolved = ConcretePackageRef(item ?? "");
            int sep = resolved.IndexOf(":/");
            return sep > 0 ? resolved.Substring(0, sep) : "";
        }

        // Review issue 6: when a package lacks the declared path, which other installed versions
        // of the same package still hold it.
        static string OtherVersionsNote(string pkg, string item)
        {
            string want = InnerPathKey(item);
            if (want == null || string.IsNullOrEmpty(pkg)) return "";
            string groupDot = LaneKey(pkg) + ".";
            var holders = new List<string>();
            try
            {
                foreach (VarPackage vp in FileManager.GetPackages())
                {
                    if (vp == null || vp.Uid == null || vp.Uid == pkg) continue;
                    if (!vp.Uid.StartsWith(groupDot, StringComparison.OrdinalIgnoreCase)) continue;
                    if (vp.FileEntries == null) continue;
                    foreach (VarFileEntry e in vp.FileEntries)
                    {
                        string path = e == null ? null : e.InternalSlashPath;
                        if (path != null && path.Replace('\\', '/').TrimStart('/').ToLowerInvariant() == want)
                        {
                            holders.Add(vp.Uid);
                            break;
                        }
                    }
                }
            }
            catch (Exception) { }
            if (holders.Count == 0) return "";
            holders.Sort(StringComparer.Ordinal);
            return ". Other installed versions still hold that path: " + string.Join(", ", holders.ToArray())
                + " -- the newest version moved it; wear one of those by its version";
        }

        // "Creator.Pack.N:/Custom/.../x.vam" -> "custom/.../x.vam": lower case, forward slashes, no
        // leading slash. Null when the address is not a package PATH ("Creator:Heels" identities,
        // built-in names), which says nothing about where a file lives.
        static string InnerPathKey(string address)
        {
            if (string.IsNullOrEmpty(address)) return null;
            int sep = address.IndexOf(":/");
            if (sep <= 0) return null;
            string inner = address.Substring(sep + 2).Replace('\\', '/').TrimStart('/');
            if (inner.IndexOf('/') < 0) return null;
            return inner.ToLowerInvariant();
        }

        // An item's own relative path: its load path, else its uid when that is a path.
        static string ItemPathKey(DAZDynamicItem di)
        {
            try { return InnerPathKey(di.dynamicRuntimeLoadPath) ?? InnerPathKey(di.uid); }
            catch (Exception) { return null; }
        }

        // An item's package version number, -1 when it has none.
        static int ItemVersion(DAZDynamicItem di)
        {
            try
            {
                string pkg = di.packageUid ?? "";
                int dot = pkg.LastIndexOf('.');
                int v;
                return dot >= 0 && int.TryParse(pkg.Substring(dot + 1), out v) ? v : -1;
            }
            catch (Exception) { return -1; }
        }

        // A '.latest' or '.minN' package address: one VaM resolves to a version, not names one.
        static bool IsFloatingRef(string address)
        {
            if (string.IsNullOrEmpty(address)) return false;
            int sep = address.IndexOf(":/");
            if (sep <= 0) return false;
            string pkg = address.Substring(0, sep);
            int dot = pkg.LastIndexOf('.');
            if (dot < 0) return false;
            string version = pkg.Substring(dot + 1);
            return version == "latest" || version.StartsWith("min");
        }

        // P8-06: a PACKAGE MORPH by its addressed .vmi path, through VaM's OWN lookup.
        //
        // NOT a walk over bank.morphs (review C1, IL-verified): a package morph is imported
        // demand-loaded unless its package sets preloadMorphs (3914 of 4408 installed morph packages
        // do not), and a demand-loaded morph sits in the bank's private _unactivatedMorphs -- absent
        // from `morphs`, with no control yet. DAZMorphBank.GetMorphByUid searches _morphsByUid, which
        // holds it, and DemandActivateMorph runs Init, creating the control a set_param needs. VaM's
        // uid for it is VarFileEntry.Uid: "<package uid>:/<path>" with forward slashes and the
        // file's own case -- so the addressed path IS the key. The lookup is case-sensitive; only
        // slashes are normalised here, never guessed at.
        static DAZMorph FindPackageMorph(DAZCharacterSelector dcs, string item)
        {
            if (dcs == null || string.IsNullOrEmpty(item)) return null;
            DAZMorphBank[] banks;
            try { banks = MorphBanks(dcs); }
            catch (Exception) { return null; }
            string slashed = item.Replace('\\', '/');
            for (int b = 0; b < banks.Length; b++)
            {
                if (banks[b] == null) continue;
                DAZMorph m = null;
                try
                {
                    m = banks[b].GetMorphByUid(item);
                    if (m == null && slashed != item) m = banks[b].GetMorphByUid(slashed);
                }
                catch (Exception) { m = null; }
                if (m != null) return m;
            }
            return null;
        }

        static DAZMorphBank[] MorphBanks(DAZCharacterSelector dcs)
        {
            return new[] { dcs.morphBank1, dcs.morphBank2, dcs.morphBank3,
                           dcs.morphBank1OtherGender };
        }

        // Rebuild one Person's dynamic-item catalogs. Every failure is captured per-type: a morph
        // bank that throws must not silently cost the caller its clothing re-sync.
        static JSONClass ResyncPerson(Atom atom, DAZCharacterSelector dcs, List<string> failures)
        {
            var pr = new JSONClass();
            pr["atom"] = atom.uid;
            try { dcs.RefreshDynamicClothes(); pr["clothes"].AsBool = true; }
            catch (Exception e)
            {
                pr["clothes"].AsBool = false;
                pr["clothesError"] = e.Message;
                failures.Add(atom.uid + ": clothes: " + e.Message);
            }
            try { dcs.RefreshDynamicHair(); pr["hair"].AsBool = true; }
            catch (Exception e)
            {
                pr["hair"].AsBool = false;
                pr["hairError"] = e.Message;
                failures.Add(atom.uid + ": hair: " + e.Message);
            }
            try
            {
                pr["packageMorphs"].AsBool = dcs.RefreshPackageMorphs();
                pr["runtimeMorphs"].AsBool = dcs.RefreshRuntimeMorphs();
            }
            catch (Exception e)
            {
                pr["morphsError"] = e.Message;
                failures.Add(atom.uid + ": morphs: " + e.Message);
            }
            return pr;
        }

        JSONNode MountPackageOp(JSONNode args, string requestId)
        {
            var sc = SuperController.singleton;
            if (sc == null) return Err("indeterminate", "SuperController not ready");

            // G-037 item 5: `packages` (a list; [] re-syncs the catalogs) is the batch form.
            JSONNode batchErr;
            List<string> batch = MountBatchList(args, out batchErr);
            if (batchErr != null) return batchErr;
            if (batch != null) return MountBatchOp(batch, args, requestId);

            string pkg = args["package"].Value;
            if (string.IsNullOrEmpty(pkg))
                return Err("internal",
                    "requires a 'package' uid, e.g. 'Creator.Pack.1' or 'Creator.Pack.latest'"
                    + ", or 'packages' (a list)");
            // A full content path is the single likeliest mistake, and it is recoverable without
            // making the caller re-read the schema.
            int sep = pkg.IndexOf(":/");
            if (sep > 0) pkg = pkg.Substring(0, sep);

            string only = args["atom"].Value;
            if (!string.IsNullOrEmpty(only) && sc.GetAtomByUid(only) == null)
                return Err("item_missing", "no atom '" + only + "' in the scene");

            float timeout = MountTimeoutSec;
            if (args["timeout"] != null && args["timeout"].Value != "")
                timeout = Mathf.Max(0.5f, Mathf.Min(60f, args["timeout"].AsFloat));

            // The item to verify by, and the whole point of it: without one, this op can only
            // report that a package's own entry list is non-empty, which live run 1 proved says
            // NOTHING about whether the content is usable. With one, success means an actual
            // DAZDynamicItem showed up on a Person.
            string verifyItem = args["verifyItem"].Value;
            if (!string.IsNullOrEmpty(verifyItem) && verifyItem.IndexOf(":/") < 0)
                return Err("internal",
                    "verifyItem must be a full addressed path like "
                    + "'Creator.Pack.1:/Custom/Clothing/Female/x/y.vam', got '" + verifyItem + "'");
            string kind = (args["kind"].Value ?? "").ToLowerInvariant();
            if (kind == "") kind = "clothing";
            if (kind != "clothing" && kind != "hair" && kind != "morph")
                return Err("internal",
                    "kind must be 'clothing', 'hair' or 'morph', got '" + kind + "'");
            bool wantHair = kind == "hair";
            bool wantMorph = kind == "morph";   // P8-06: verified in the Person's morph banks

            // SINGLE-FLIGHT, per package. Two concurrent mounts of the SAME uid would both observe
            // an entry count of 0 and both enter the unregister-then-reregister recovery, so one
            // coroutine can read the package midway through the other's unregister. The bridge must
            // not assume the hub serialises for it -- it is a writable surface on a loopback socket,
            // the same reasoning CaptureOps applies to its capture lane. Keyed by package rather
            // than global, because mounting two DIFFERENT packages concurrently is harmless.
            if (MountLaneBusy(pkg))
                return Err("queue_full",
                    "a mount of '" + pkg + "' is already running; wait for it and retry");

            var reply = new AsyncReply(this, requestId);
            _pendingReplies.Add(reply);
            _mountsInFlight[LaneKey(pkg)] = Time.frameCount;
            Coroutine started = null;
            // Claim and start are paired: StartCoroutine runs the body synchronously up to its first
            // yield, so the coroutine may already have released the claim by the time this returns.
            try
            {
                started = StartCoroutine(
                    MountPackageCo(reply, pkg, only, timeout, verifyItem, wantHair, wantMorph,
                                   _Truthy(args["enable"])));
            }
            catch (Exception e)
            {
                Logger.LogError("[vam-mcp] mount_package coroutine failed to start: " + e.Message);
            }
            if (started == null && !reply.Sent)
            {
                _pendingReplies.Remove(reply);
                _mountsInFlight.Remove(LaneKey(pkg));
                return Err("internal", "could not be started (plugin host inactive)");
            }
            return AsyncPending;
        }


        // The ACTIVATION step, shared by wear_item and load_scene's recovery so the two cannot
        // drift. Extracted rather than copied: the bool-param-then-native sequence below is the
        // part the sibling proved is load-bearing, and a second hand-written copy would eventually
        // lose the fallback in one of them.
        //
        // Returns false with `err` set when neither path toggled the item. `via` names WHICH path
        // worked, because a caller comparing two items needs to know they were activated the same
        // way.
        static bool TryActivate(DAZCharacterSelector dcs, DAZDynamicItem di, bool wantHair,
                                bool worn, out string via, out string err)
        {
            via = "boolParam";
            err = null;
            string key = (wantHair ? "hair:" : "clothing:") + di.uid;
            try
            {
                JSONStorableBool jb = dcs.GetBoolJSONParam(key);
                if (jb != null) { jb.val = worn; return true; }
                err = "no bool param '" + key + "' on the geometry storable";
            }
            catch (Exception e) { err = e.Message; }

            // NATIVE FALLBACK. The bool param is a UI binding, not a purpose-built API, and the
            // sibling kept a native fallback even with the item already resolved -- which implies
            // the exact-uid key is not universally reliable.
            try
            {
                if (wantHair) dcs.SetActiveHairItem(di.uid, worn, false);
                else dcs.SetActiveClothingItem(di.uid, worn, false);
                via = "native";
                err = null;
                return true;
            }
            catch (Exception e)
            {
                err = (err ?? "") + "; native: " + e.Message;
                return false;
            }
        }

        // C#5: no yield inside a try/catch, so each fallible step is a non-yielding call that
        // catches internally. The try/FINALLY exists only to guarantee an answer.
        // What the shared mount produced, for the caller to act on. A class rather than out-params
        // because a coroutine cannot have them.
        sealed class MountOutcome
        {
            public bool Resolved;
            public DAZDynamicItem Item;
            public DAZMorph Morph;   // P8-06: set instead of Item when verifying a morph
            // Refusal audit phase 6b (#40): the caller passed enable:true (an INPUT).
            public bool EnableUserDisabled;
            // Review of perf-followups-2 (M3), an INPUT set only by scene recovery: when neither VPB
            // nor VaM knows the package after the settle, stop at once (NotFound) instead of polling
            // the whole budget for a package that is not on this machine.
            public bool FailFastIfUnknown;
            public bool NotFound;
            // OUTPUT: the step used its whole budget without the item (and not because the package
            // lacks it) -- "ran out of time", which is not "not installed".
            public bool TimedOut;
            public int Entries;
            public List<KeyValuePair<Atom, DAZCharacterSelector>> Targets =
                new List<KeyValuePair<Atom, DAZCharacterSelector>>();
            public JSONArray Persons = new JSONArray();
        }

        // THE mount. Shared by mount_package and wear_item so there is exactly ONE implementation of
        // a sequence this hard to get right -- two copies would drift, and every correction so far
        // (recovery gated on the miss, the rebuild inside the retry, the Tier-0 enable guard) would
        // have had to be made twice. Writes its diagnostics into `content`; the VERDICT is the
        // caller's, because "mounted" and "worn" are different claims.
        // `resync` false (G-037 batch mount): no per-round catalog rebuild -- the batch rebuilds
        // once, after its last package; package-level resolution (entries) does not need one.
        IEnumerator MountCoreCo(string pkg, string only, float timeout, string verifyItem,
                                bool wantHair, JSONClass content, List<string> failures,
                                MountOutcome outcome, bool wantMorph = false, bool resync = true)
        {
            {
                // 1. VPB on-demand register. Best-effort: absent VPB is a normal configuration, not
                //    an error -- step 4 mounts natively.
                string vpbNote;
                string varPath = null;
                try { varPath = VpbRegisterOnDemand(pkg, out vpbNote); }
                catch (Exception e) { vpbNote = "VPB register threw: " + e.Message; varPath = null; }
                content["usedVpb"].AsBool = varPath != null;
                if (vpbNote != null) content["vpbNote"] = vpbNote;
                if (varPath != null) content["vpbPath"] = varPath;

                // 2. Let the register settle BEFORE reading anything. VPB mounts a fresh package
                //    asynchronously, so a same-frame read reports "not registered" for a package
                //    that is about to appear -- which used to make the diagnostics lie even when
                //    the mount later succeeded.
                for (int i = 0; i < MountSettleFrames; i++) yield return new WaitForEndOfFrame();

                // 3. Enable natively so FileManager resolves paths inside the package, and record
                //    the state as observed AFTER the settle.
                VarPackage vp = GetPackageSafe(pkg);
                content["registered"].AsBool = vp != null;
                if (vp == null && varPath == null && outcome.FailFastIfUnknown)
                {
                    outcome.NotFound = true;
                    content["notFound"].AsBool = true;
                    content["entryCount"].AsInt = 0;
                    yield break;
                }
                if (vp != null)
                {
                    try
                    {
                        bool userDisabled = !vp.Enabled && UserDisabledMarkerExists(vp);
                        // A wear retry remounts: keep the FIRST mount's account of what the user
                        // had, not the post-enable state (review of phase 6b, M7).
                        if (!content["enabledUserDisabled"].AsBool)
                        {
                            content["wasEnabled"].AsBool = vp.Enabled;
                            content["userDisabled"].AsBool = userDisabled;
                        }
                        if (userDisabled && outcome.EnableUserDisabled)
                        {
                            // Refusal audit phase 6b (#40): the caller passed enable:true, which
                            // the user's client showed them. Exactly what VaM's own Enable does:
                            // the setter removes the marker and refreshes. Said, not hidden.
                            // The setter REFRESHES, which unregisters every package mounted
                            // from outside AddonPackages (review of phase 6b, I1): say which.
                            var before = new HashSet<string>(StringComparer.Ordinal);
                            foreach (VarPackage p in RegisteredPackages()) before.Add(p.Uid ?? "");
                            vp.Enabled = true;
                            var dropped = new JSONArray();
                            var after = new HashSet<string>(StringComparer.Ordinal);
                            foreach (VarPackage p in RegisteredPackages()) after.Add(p.Uid ?? "");
                            foreach (string uid in before)
                                if (uid != pkg && !after.Contains(uid) && dropped.Count < 20)
                                    dropped.Add(new JSONData(uid));
                            content["enabledUserDisabled"].AsBool = vp.Enabled;
                            content["droppedMounts"] = dropped;
                            content["enabledNote"] = "package '" + pkg + "' was disabled by "
                                + "the user and is now ENABLED, as VaM's own Enable does: its "
                                + "'.disabled' marker was removed, so it stays enabled for later "
                                + "sessions too. To undo, disable it again in VaM."
                                + (dropped.Count > 0
                                    ? " VaM's Enable also refreshed its package list, which "
                                      + "unregistered " + dropped.Count + " package(s) mounted "
                                      + "from outside AddonPackages (droppedMounts): re-mount "
                                      + "them, or reload the scene, if the scene uses them."
                                    : "");
                        }
                        else if (userDisabled)
                        {
                            // THEIR decision: enabling would delete the marker off disk.
                            failures.Add("package '" + pkg + "' is DISABLED BY THE USER (a "
                                + "'.disabled' marker sits next to the .var). To use it, resend "
                                + "with enable: true (it enables the package as VaM's own Enable "
                                + "does, removing the marker for good), or enable it in VaM.");
                        }
                        else if (!vp.Enabled)
                        {
                            vp.Enabled = true;
                        }
                        content["nowEnabled"].AsBool = vp.Enabled;
                        if (string.IsNullOrEmpty(varPath)) varPath = vp.Path;
                    }
                    catch (Exception e)
                    {
                        content["enableError"] = e.Message;
                        failures.Add("enable: " + e.Message);
                    }
                }

                // 4. Collect the Persons whose catalogs this mount has to rebuild. Done BEFORE the
                //    poll, because the poll needs them: rebuilding the catalog is what makes a
                //    newly-indexed item resolvable, so it belongs INSIDE the retry, not after it.
                var sc = SuperController.singleton;
                var targets = new List<KeyValuePair<Atom, DAZCharacterSelector>>();
                if (sc != null && resync)
                {
                    foreach (Atom a in sc.GetAtoms())
                    {
                        if (a == null || a.type != "Person") continue;
                        if (!string.IsNullOrEmpty(only) && a.uid != only) continue;
                        DAZCharacterSelector dcs = null;
                        try { dcs = a.GetStorableByID("geometry") as DAZCharacterSelector; }
                        catch (Exception) { }
                        if (dcs != null) targets.Add(new KeyValuePair<Atom, DAZCharacterSelector>(a, dcs));
                    }
                }

                // 5. POLL until the content is actually there, rebuilding the catalog each round and
                //    recovering once if it stays missing. NOTE the absence of a
                //    FileManager.Refresh(): it would unregister this package outright (header IL).
                //
                //    THE GROUND TRUTH DEPENDS ON WHAT WE WERE ASKED. With a verifyItem it is
                //    item-level: did a DAZDynamicItem for that content appear on a Person. Without
                //    one, all this op can honestly check is that the package contributed entries --
                //    and live run 1 proved that is NOT the same thing, which is why the verdict says
                //    so rather than pretending otherwise.
                //
                //    RECOVERY IS GATED ON THE MISS, NOT ON entries == 0. That was the ported bug:
                //    VPB pre-registers on-demand packages, so entries was already non-zero and the
                //    unregister-then-reregister step -- the only thing that rebuilds those entries
                //    into the index the catalog is actually built from -- was skipped in exactly the
                //    case that needed it.
                var persons = new JSONArray();
                int entries = PackageEntryCount(GetPackageSafe(pkg));
                content["entriesBeforeRecovery"].AsInt = entries;
                // Set explicitly: VaM's own SimpleJSON COMMITS a read of a missing key (IL), so a
                // later read would add it to live replies anyway -- this way stub and live agree.
                content["notInPackage"].AsBool = false;
                bool verifying = !string.IsNullOrEmpty(verifyItem);
                float t0 = Time.realtimeSinceStartup;
                bool recoveryTried = false;
                bool resolved = false;
                DAZDynamicItem found = null;
                int rounds = 0;

                while (true)
                {
                    persons = new JSONArray();
                    var roundFailures = new List<string>();
                    for (int i = 0; i < targets.Count; i++)
                        persons.Add(ResyncPerson(targets[i].Key, targets[i].Value, roundFailures));
                    for (int i = 0; i < MountResyncFrames; i++) yield return new WaitForEndOfFrame();

                    entries = PackageEntryCount(GetPackageSafe(pkg));
                    found = null;
                    DAZMorph morph = null;
                    if (verifying && wantMorph)
                    {
                        // The banks were rebuilt by ResyncPerson (RefreshPackageMorphs) above.
                        for (int i = 0; i < targets.Count && morph == null; i++)
                            morph = FindPackageMorph(targets[i].Value, verifyItem);
                        outcome.Morph = morph;
                        resolved = morph != null;
                    }
                    else if (verifying)
                    {
                        for (int i = 0; i < targets.Count && found == null; i++)
                            found = FindDynamicItem(targets[i].Value, wantHair, verifyItem);
                        resolved = found != null;
                        // Review of the same-path fix (issue 5): rule (a) can satisfy the verify
                        // with ANOTHER version's item at the same path; say which.
                        if (found != null)
                        {
                            string fp = null;
                            try { fp = found.packageUid; }
                            catch (Exception) { }
                            if (!string.IsNullOrEmpty(fp)) content["resolvedPackage"] = fp;
                        }
                    }
                    else
                    {
                        resolved = entries > 0;
                    }
                    rounds++;

                    // Keep only the LAST round's per-type failures: an earlier round's miss is not a
                    // failure, it is the reason we are still looping.
                    if (resolved || Time.realtimeSinceStartup - t0 >= timeout)
                    {
                        failures.AddRange(roundFailures);
                        break;
                    }
                    // B1: an item the package's own file list shows it does NOT hold is not a
                    // recovery case -- re-registering an in-use package cannot add a file the .var
                    // lacks. Refuse now, instead of rebuilding and then waiting out the timeout.
                    // (After a recovery too: a rebuilt list that still lacks the item is final.)
                    if (verifying && PackageListsPath(GetPackageSafe(pkg), verifyItem) == false)
                    {
                        content["notInPackage"].AsBool = true;
                        failures.AddRange(roundFailures);
                        failures.Add("'" + pkg + "' does not contain '" + verifyItem + "' (its "
                            + entries + " files do not include that relative path), so there "
                            + "is nothing to mount and the package was not re-registered -- check "
                            + "the exact path inside the .var" + OtherVersionsNote(pkg, verifyItem));
                        break;
                    }
                    if (!recoveryTried)
                    {
                        VarPackage now = GetPackageSafe(pkg);
                        if (now != null)
                        {
                            try { if (string.IsNullOrEmpty(varPath)) varPath = now.Path; }
                            catch (Exception) { }
                        }
                        RebuildPackageEntries(pkg, varPath, content);
                        recoveryTried = true;
                    }
                    yield return new WaitForEndOfFrame();
                }
                content["waitedSec"].AsFloat = Time.realtimeSinceStartup - t0;
                outcome.TimedOut = !resolved && !content["notInPackage"].AsBool
                    && Time.realtimeSinceStartup - t0 >= timeout;
                content["rounds"].AsInt = rounds;
                content["recoveryAttempted"].AsBool = recoveryTried;
                // Judged at the END (P05-4 k): a rebuild whose entries arrived frames later still
                // recovered the package. Entries were 0 before recovery, so entries now is its effect.
                if (recoveryTried) content["recovered"].AsBool = entries > 0;
                content["entryCount"].AsInt = entries;

                outcome.Resolved = resolved;
                outcome.Item = found;
                outcome.Entries = entries;
                outcome.Targets = targets;
                outcome.Persons = persons;
            }
        }

        // C#5: no yield inside a try/catch, so each fallible step is a non-yielding call that
        // catches internally. The try/FINALLY exists only to guarantee an answer.
        IEnumerator MountPackageCo(AsyncReply reply, string pkg, string only, float timeout,
                                   string verifyItem, bool wantHair, bool wantMorph = false,
                                   bool enable = false)
        {
            try
            {
                var content = new JSONClass();
                var failures = new List<string>();
                var outcome = new MountOutcome { EnableUserDisabled = enable };
                content["package"] = pkg;

                yield return StartCoroutine(MountCoreCo(pkg, only, timeout, verifyItem, wantHair,
                                                        content, failures, outcome, wantMorph));

                bool verifying = !string.IsNullOrEmpty(verifyItem);
                DAZDynamicItem found = outcome.Item;
                int entries = outcome.Entries;
                var persons = outcome.Persons;
                bool mounted = outcome.Resolved;
                content["mounted"].AsBool = mounted;
                content["verifiedByItem"].AsBool = verifying;
                if (verifying)
                {
                    content["item"] = verifyItem;
                    content["itemKind"] = wantMorph ? "morph" : (wantHair ? "hair" : "clothing");
                    if (outcome.Morph != null)
                    {
                        // What a caller needs next: the morph's uid, and the param name set_param
                        // takes on the Person's `geometry` storable (empty = no registered control).
                        content["resolvedUid"] = outcome.Morph.uid ?? "";
                        content["paramName"] = outcome.Morph.jsonFloat != null
                            ? (outcome.Morph.jsonFloat.name ?? "") : "";
                        content["displayName"] = outcome.Morph.resolvedDisplayName ?? "";
                    }
                    if (found != null)
                    {
                        // The RESOLVED uid, which is what a later add must address -- it is often not
                        // the path that was passed in.
                        content["resolvedUid"] = found.uid ?? "";
                        content["loadPath"] = found.dynamicRuntimeLoadPath ?? "";
                    }
                }
                // B1: when the package's own file list already said it lacks the item, that precise
                // reason is the failure; the generic "probably not installed" would contradict it.
                if (!mounted && !content["notInPackage"].AsBool)
                {
                    failures.Add(verifying
                        ? ("item '" + verifyItem + "' did not appear in any Person's "
                           + (wantMorph ? "morph banks" : (wantHair ? "hair" : "clothing"))
                           + " catalog after mounting (entryCount=" + entries + ") -- the package is "
                           + "probably not installed, or the path is wrong; check the exact path "
                           + "inside the .var")
                        : ("package '" + pkg + "' contributed no file entries -- it is probably not "
                           + "installed under AddonPackages or any on-demand store"));
                }

                content["persons"] = persons;
                content["personCount"].AsInt = persons.Count;
                if (persons.Count == 0)
                {
                    content["resyncNote"] = string.IsNullOrEmpty(only)
                        ? "no Person atoms in the scene, so no per-Person catalog was rebuilt"
                        : ("atom '" + only + "' is not a Person with a geometry storable");
                }

                var failed = new JSONArray();
                for (int i = 0; i < failures.Count; i++) failed.Add(new JSONData(failures[i]));
                content["failures"] = failed;
                // A composite op must say whether EVERY step worked -- a caller that reads only the
                // envelope's ok flag would otherwise treat a half-done mount as a success.
                content["complete"].AsBool = failures.Count == 0;

                // ONE field that answers "what happened", so a caller never has to synthesise a
                // verdict out of mounted + complete + the envelope's ok flag (agent-operator
                // review).
                //
                // P3-27: a mount that did NOT mount is now a typed ERROR. It used to return
                // ok=true because the hub discarded content on an error, so failing honestly meant
                // throwing away entryCount/failures/recoveryError/vpbNote -- the op had to pick
                // between an honest verdict and a usable one. P3-17 removed that, and a
                // success-shaped envelope for an intent that failed is the worse default: an agent
                // that branches on isError (most do) would sail past it.
                //
                // `partial` and `mounted` stay ok=true, and that is not inconsistency: in both the
                // content IS resolvable, so the caller's intent succeeded. Only not_found means it
                // did not.
                //
                //   not_found = the content did not become resolvable; it cannot be used.
                //   partial   = it resolved, but some catalog rebuild failed; see failures.
                //   mounted   = usable. With verifiedByItem=true that means an actual item appeared;
                //               without it, only that the package contributed entries, which is a
                //               WEAKER claim (see `scope`).
                content["status"] = !mounted ? "not_found"
                    : (failures.Count > 0 ? "partial" : "mounted");
                // Said in the RESPONSE, not only in a tool description the caller may no longer be
                // holding by the time it decides whether to retry. A missing package stays missing,
                // so a retry loop can only spin.
                content["retryable"].AsBool = false;
                // SCOPE, said plainly rather than left to be assumed -- and MEASURED live, not
                // theorised: four packages once reported mounted=true with 5-9 entries while the
                // Person gained ZERO clothing params for them. An entry count is a fact about the
                // package's own list, not about whether anything became usable.
                content["scope"] = verifying
                    ? "item-level: a matching item resolved on a Person's catalog"
                    : "package-level ONLY -- entryCount does NOT mean an item is usable; pass "
                      + "verifyItem to get an item-level answer";
                if (!mounted)
                {
                    // ITEM_MISSING is the honest category: the thing asked for is not there. Note
                    // the hub classes it RETRIABLE while `retryable` in the content says false --
                    // the content is the more specific signal and it travels with the error, so
                    // the coarse classification is not the last word a caller sees.
                    reply.Send(Err("item_missing",
                        "'" + pkg + "' did not become resolvable", content));
                    yield break;
                }
                reply.Send(Ok(content));
            }
            finally
            {
                _mountsInFlight.Remove(LaneKey(pkg));
                reply.Send(Err("internal", "ended without producing a result"));
            }
        }

        // --- P3-06: put an item ON a Person ------------------------------------------------------

        // The item's per-item sub-storables. Their PRESENCE is the strongest available "the mesh and
        // materials actually instantiated" signal -- they register only once the async load
        // finishes -- and they are exactly what a recolour then targets. Ported from the sibling,
        // where this replaced an availability check that read FALSE for a worn item and so never
        // broke its poll.
        static List<string> ItemSubStorables(Atom atom, DAZDynamicItem di)
        {
            var found = new List<string>();
            if (atom == null || di == null) return found;
            string want = NormName(di.displayName);
            if (want.Length == 0) return found;
            List<string> ids;
            try { ids = atom.GetStorableIDs(); }
            catch (Exception) { return found; }
            if (ids == null) return found;
            for (int i = 0; i < ids.Count; i++)
            {
                string sid = ids[i];
                if (sid == null) continue;
                if (!NormName(sid).Contains(want)) continue;
                if (sid.Contains("Material") || sid.EndsWith("Sim") || sid.Contains("Sim2"))
                    found.Add(sid);
            }
            return found;
        }

        // G-040 finding 3: is a worn item LOADED? A runtime item (made from a package or loose .vam;
        // DAZCharacterSelector.SyncCustomItems sets isDynamicRuntimeLoaded) needs its material/sim
        // sub-storables: its JSONStorableDynamic.ready only says the TEMPLATE is in -- VaM's own
        // DelayLoad*CreatorItem waits for ready and THEN loads the .vam. A built-in item is loaded
        // when VaM says ready: OnLoadComplete sets it after RegisterDynamicObjs on every load path,
        // and VaM counts its "loaded hair/clothing items" by it (ReportMemory). Live, the built-in
        // 'SimV2 Hair' registered no material storable and timed out while plainly on.
        static bool WearLoaded(DAZDynamicItem di, List<string> subs, out string by)
        {
            by = "";
            if (subs != null && subs.Count > 0) { by = "subStorables"; return true; }
            if (di != null && !di.isDynamicRuntimeLoaded && di.ready) { by = "ready"; return true; }
            return false;
        }

        // ---- P3-20: the outfit workflow -- SEE what is worn, and STRIP it -----------------------
        //
        // The creator review's point was that `wear_item` is the right primitive but the JOB is
        // "give her this outfit", which needs two things the surface did not have: a way to see
        // what is ALREADY on (describe_atom was never built for it -- a Person has 288 storables
        // and the worn set is not one of them), and a way to take it all off.
        //
        // The MATERIAL half of that review is already answered by the generic surface: `set_param`
        // reaches JSONStorableColor and JSONStorableUrl, so Specular/Subsurface, the gloss/alpha
        // floats and texture swaps all work TODAY. What was missing was DISCOVERABILITY -- knowing
        // which storable ids to aim at. `wear_item` already hands those back for an item it just
        // put on; this hands them back for everything already worn, using the SAME helper, so the
        // two cannot describe the same item differently.
        JSONNode WornItemsOp(JSONNode args)
        {
            var sc = SuperController.singleton;
            if (sc == null) return Err("indeterminate", "SuperController not ready");
            string uid = args["atom"].Value;
            if (string.IsNullOrEmpty(uid)) return Err("bad_request", "'atom' is required");
            var atom = sc.GetAtomByUid(uid);
            if (atom == null) return Err("not_found", "atom not found: " + uid);

            DAZCharacterSelector dcs = null;
            try { dcs = atom.GetStorableByID("geometry") as DAZCharacterSelector; }
            catch (Exception) { }
            if (dcs == null)
                return Err("bad_request",
                    "atom '" + uid + "' has no 'geometry' storable, so it is not a "
                    + "Person and wears nothing.");

            string kind = args["kind"].Value;
            if (string.IsNullOrEmpty(kind)) kind = "both";
            kind = kind.ToLowerInvariant();
            if (kind != "clothing" && kind != "hair" && kind != "both")
                return Err("bad_request",
                    "'kind' must be clothing, hair or both (got '" + kind + "')");

            var content = new JSONClass();
            content["atom"] = uid;
            content["kind"] = kind;
            var rows = new JSONArray();
            if (kind != "hair") CollectWorn(atom, dcs, false, rows);
            if (kind != "clothing") CollectWorn(atom, dcs, true, rows);
            content["items"] = rows;
            content["count"].AsInt = rows.Count;
            content["character"] = CharacterNode(dcs);
            content["recolourWith"] =
                "vam_core_set_param on a materialStorables entry, param 'Diffuse Color', value "
                + "'#RRGGBB'. The same storable also carries 'Specular Color', 'Subsurface Color' "
                + "and float knobs (Gloss, Alpha Adjust) -- diffuse alone can look flat next to "
                + "the original. A texture swap is set_param on a url param of the same storable.";
            return Ok(content);
        }

        // G-037 item 2: the character (skin) the Person wears and its UV set. UVname is a field of
        // DAZCharacter and of no storable, so this is the only route to it; AltFuta's graft needs a
        // Base Female UV, and VaM's default female is UV Olympia (live 2026-07-19). Gender is VaM's
        // own `gender` property, not inferred. A field that cannot be read is ABSENT, never a
        // default that would look like a reading (G-02).
        static JSONClass CharacterNode(DAZCharacterSelector dcs)
        {
            var ch = new JSONClass();
            DAZCharacter c = null;
            try { c = dcs.selectedCharacter; }
            catch (Exception) { }
            try { ch["gender"] = dcs.gender.ToString().ToLowerInvariant(); }
            catch (Exception) { }
            if (c == null)
            {
                ch["name"] = "";
                ch["note"] = "no character is selected on this Person yet";
            }
            else
            {
                ch["name"] = c.displayName ?? "";
                ch["uvName"] = c.UVname ?? "";
                ch["isMale"].AsBool = c.isMale;
            }
            JSONStorableBool umm = null;
            try { umm = dcs.GetBoolJSONParam("useMaleMorphsOnFemale"); }
            catch (Exception) { }
            if (umm != null) ch["useMaleMorphsOnFemale"].AsBool = umm.val;
            return ch;
        }

        // WHICH SIGNAL SAYS "WORN". Not `di.active`, or not only it. Two dozen lines below,
        // WornAccordingToCatalog records why: across five live runs the live bool-param view agreed
        // with the RENDER every time and `di.active` did not, including a run that claimed worn
        // against 45 changed pixels in a million. So this asks the CATALOG first and falls back to
        // the item flag only where the catalog has no param for the item (the native activation
        // path registers none) -- and each row says WHICH view answered, so a caller comparing two
        // items is never silently reading two different signals.
        //
        // The param names are enumerated ONCE per call, into a map keyed by the normalised name.
        // `clothingItems` is the whole AVAILABLE catalog -- thousands of entries on a real install
        // -- so calling WornAccordingToCatalog per item would rescan every name for every item and
        // turn a listing into a quadratic sweep. With the map in hand each item costs one lookup
        // plus one value read, which is why this reads the value here instead of reusing that
        // helper. The helper stays as-is: its callers hold ONE key and want the scan.
        static void CollectWorn(Atom atom, DAZCharacterSelector dcs, bool hair, JSONArray into)
        {
            DAZDynamicItem[] src = null;
            try { src = hair ? (DAZDynamicItem[])dcs.hairItems : (DAZDynamicItem[])dcs.clothingItems; }
            catch (Exception) { return; }
            if (src == null) return;

            var known = new Dictionary<string, string>();
            List<string> names = null;
            try { names = dcs.GetBoolParamNames(); }
            catch (Exception) { }
            if (names != null)
                for (int i = 0; i < names.Count; i++)
                    if (names[i] != null) known[NormKey(names[i])] = names[i];

            for (int i = 0; i < src.Length; i++)
            {
                DAZDynamicItem di = src[i];
                if (di == null) continue;
                bool objectActive = ItemObjectActive(di);
                string key = (hair ? "hair:" : "clothing:") + (di.uid ?? "");
                string liveName;
                bool catalogKnows = known.TryGetValue(NormKey(key), out liveName);
                string signal = catalogKnows ? "catalog" : "objectFlag";
                bool worn = objectActive;
                if (catalogKnows)
                {
                    worn = false;
                    try
                    {
                        JSONStorableBool live = dcs.GetBoolJSONParam(liveName);
                        worn = live != null && live.val;
                    }
                    catch (Exception) { }
                }
                if (!worn) continue;
                var row = new JSONClass();
                row["uid"] = di.uid ?? "";
                row["displayName"] = di.displayName ?? "";
                row["kind"] = hair ? "hair" : "clothing";
                row["package"] = di.packageUid ?? "";
                row["wornSignal"] = signal;
                // Reported even when it agrees, so a DISAGREEMENT is visible in the evidence file
                // rather than resolved out of sight. The catalog wins; this says what it overrode.
                row["objectActive"].AsBool = objectActive;
                // The SAME helper wear_item uses, so a recolour target is described identically
                // whether the item was just put on or was already there.
                var subs = ItemSubStorables(atom, di);
                var mats = new JSONArray();
                for (int j = 0; j < subs.Count; j++)
                    if (subs[j].Contains("Material")) mats.Add(new JSONData(subs[j]));
                row["materialStorables"] = mats;
                into.Add(row);
            }
        }

        // STRIP. Wraps VaM's OWN RemoveAllRealClothing / RemoveAllHair rather than looping
        // SetActiveClothingItem ourselves.
        //
        // `RemoveAllRealClothing`, NOT `RemoveAllClothing`, and the difference is read from the IL
        // rather than guessed: BOTH skip items whose `locked` flag is set (so neither strips
        // something the user pinned), but the plain one also removes items where `isRealItem` is
        // false -- VaM's non-real/system items. An outfit change should take off the OUTFIT, not
        // whatever else the character model counts as clothing. `includeNonReal:true` opts into the
        // wider one for a caller who really wants everything.
        JSONNode RemoveAllWornOp(JSONNode args)
        {
            var sc = SuperController.singleton;
            if (sc == null) return Err("indeterminate", "SuperController not ready");
            string uid = args["atom"].Value;
            if (string.IsNullOrEmpty(uid))
                return Err("bad_request", "'atom' is required");
            var atom = sc.GetAtomByUid(uid);
            if (atom == null) return Err("not_found", "atom not found: " + uid);

            DAZCharacterSelector dcs = null;
            try { dcs = atom.GetStorableByID("geometry") as DAZCharacterSelector; }
            catch (Exception) { }
            if (dcs == null)
                return Err("bad_request",
                    "atom '" + uid + "' has no 'geometry' storable.");

            string kind = args["kind"].Value;
            if (string.IsNullOrEmpty(kind)) kind = "both";
            kind = kind.ToLowerInvariant();
            if (kind != "clothing" && kind != "hair" && kind != "both")
                return Err("bad_request",
                    "'kind' must be clothing, hair or both (got '" + kind + "')");
            // `_Truthy`, NOT `.AsBool`, and not because a test caught it: the wire sends VaM's
            // quoted-string booleans, and real SimpleJSON's AsBool treats a non-empty unparseable
            // string as TRUE -- so a caller sending "0" or "no" would get the WIDER strip they were
            // opting out of. Every other argument in this plugin already goes through _Truthy for
            // exactly that reason (see CaptureOps). The stub's AsBool is hand-written and safer than
            // the real one, so no unit test here can tell the two apart -- this is a fix made from
            // the documented hazard, and it is stated plainly rather than dressed up as tested.
            bool includeNonReal = _Truthy(args["includeNonReal"]);

            var content = new JSONClass();
            content["atom"] = uid;
            content["kind"] = kind;
            var before = new JSONArray();
            if (kind != "hair") CollectWorn(atom, dcs, false, before);
            if (kind != "clothing") CollectWorn(atom, dcs, true, before);
            content["wornBefore"].AsInt = before.Count;

            try
            {
                if (kind != "hair")
                {
                    if (includeNonReal) dcs.RemoveAllClothing();
                    else dcs.RemoveAllRealClothing();
                }
                if (kind != "clothing") dcs.RemoveAllHair();
            }
            catch (Exception e)
            {
                // RE-READ EVEN HERE. The clothing call can succeed and the hair call throw, which
                // leaves the Person half-stripped -- and an error carrying only `wornBefore` cannot
                // be told apart from "nothing happened", which is the worse of the two for a caller
                // deciding whether to retry. The op preaches verify-by-re-reading three lines
                // below; the failure path is where that matters most.
                var partial = new JSONArray();
                try
                {
                    if (kind != "hair") CollectWorn(atom, dcs, false, partial);
                    if (kind != "clothing") CollectWorn(atom, dcs, true, partial);
                    content["wornAfter"].AsInt = partial.Count;
                    content["removed"].AsInt = before.Count - partial.Count;
                    content["stillWorn"] = partial;
                    content["partial"].AsBool = partial.Count != before.Count;
                }
                catch (Exception)
                {
                    content["wornAfter"] = "unknown";  // the re-read itself failed: say so
                }
                return Err("provider_error", "VaM threw: " + e.Message, content);
            }

            // VERIFY BY RE-READING, not by the void call returning. Anything still listed is either
            // LOCKED or non-real, and naming what stayed beats reporting a count that looks wrong.
            var after = new JSONArray();
            if (kind != "hair") CollectWorn(atom, dcs, false, after);
            if (kind != "clothing") CollectWorn(atom, dcs, true, after);
            content["wornAfter"].AsInt = after.Count;
            content["removed"].AsInt = before.Count - after.Count;
            content["stillWorn"] = after;
            content["removeMeans"] =
                "VaM's own RemoveAll" + (includeNonReal ? "Clothing" : "RealClothing")
                + "/RemoveAllHair ran and the worn set was RE-READ afterwards. Anything under "
                + "'stillWorn' is LOCKED, or (by default) not a 'real' clothing item -- pass "
                + "includeNonReal:true to strip those too.";
            return Ok(content);
        }

        // Is the item worn, ACCORDING TO THE LIVE CATALOG?
        //
        // This deliberately does NOT read back the JSONStorableBool the op just wrote to. That
        // object can outlive the catalog entry it came from -- after a recovery unregisters and
        // re-registers the package and the catalogs are rebuilt, a held reference still answers
        // happily while the live catalog no longer lists the item at all. Reading it back would be
        // a self-fulfilling check.
        //
        // Instead it re-ENUMERATES the geometry's bool param names and requires a name for this
        // item to EXIST there, then reads that name's value fresh. That is exactly the view
        // `content-status` takes, and across five live runs it agreed with the RENDER every time
        // while `di.active` + sub-storables did not -- including one run reporting
        // worn/complete/reverified=true against 45 changed pixels out of a million.
        static bool WornAccordingToCatalog(DAZCharacterSelector dcs, string paramKey)
        {
            if (dcs == null || string.IsNullOrEmpty(paramKey)) return false;
            List<string> names;
            try { names = dcs.GetBoolParamNames(); }
            catch (Exception) { return false; }
            if (names == null) return false;
            string want = NormKey(paramKey);
            for (int i = 0; i < names.Count; i++)
            {
                if (names[i] == null || NormKey(names[i]) != want) continue;
                try
                {
                    JSONStorableBool live = dcs.GetBoolJSONParam(names[i]);
                    return live != null && live.val;
                }
                catch (Exception) { return false; }
            }
            return false;   // no param for this item in the LIVE list: it is not wearable, so not worn
        }

        // Does the live catalog even KNOW this item? When it does not, the catalog view cannot
        // answer at all and the item object is the only signal left -- which happens on the native
        // activation path, where VaM registered no bool param. Callers report WHICH view they used
        // rather than silently mixing them.
        static bool CatalogKnowsParam(DAZCharacterSelector dcs, string paramKey)
        {
            if (dcs == null || string.IsNullOrEmpty(paramKey)) return false;
            List<string> names;
            try { names = dcs.GetBoolParamNames(); }
            catch (Exception) { return false; }
            if (names == null) return false;
            string want = NormKey(paramKey);
            for (int i = 0; i < names.Count; i++)
                if (names[i] != null && NormKey(names[i]) == want) return true;
            return false;
        }

        static bool ItemObjectActive(DAZDynamicItem di)
        {
            try { return di != null && di.active; }
            catch (Exception) { return false; }
        }

        // How long to wait for the mesh to instantiate after activation. Separate from the mount
        // deadline: mounting is index work, this is asset loading, and a big item genuinely takes
        // seconds.
        const float WearLoadTimeoutSec = 15f;

        // Frames between polls while holding a freshly-worn item to see whether it STAYS worn.
        const int WearReverifyFrames = 20;

        // How long a worn item must survive before we believe it. MEASURED, not guessed: with a
        // 20-frame (~0.33s) re-check, two consecutive live acceptance runs reported worn=true with
        // BOTH views agreeing and no failures, and the item was gone by the time the next call and
        // the screenshot ran a few seconds later. The drop lands outside a third of a second.
        const float WearHoldSec = 4f;

        // One retry. THIS IS A MITIGATION, NOT AN EXPLANATION -- what unregisters the package out
        // from under a freshly-mounted item is still unknown, and calling this a fix would be
        // claiming knowledge we do not have. What the live evidence does say is narrow and
        // consistent: across two runs of five wear cycles, the FIRST wear in a session failed both
        // times (0/2) and every later wear succeeded (8/8). The first wear is the one that has to
        // mount the package. So a re-mount-and-re-apply is worth exactly one attempt; if the item
        // drops again the op reports the failure rather than grinding.
        const int WearMaxAttempts = 2;

        // Hard ceiling on one morph search. A Person carries ~10k morphs and P1-27 settled that
        // an agent must never be handed that list; a caller can page by narrowing the query.
        const int MaxMorphResults = 100;

        // Below this a morph is 'not applied'. VaM stores morph values as floats that settle to
        // tiny non-zero residues, so an exact == 0 test would report thousands as active.
        const float MorphActiveEpsilon = 0.0001f;

        JSONNode WearItemOp(JSONNode args, string requestId)
        {
            var sc = SuperController.singleton;
            if (sc == null) return Err("indeterminate", "SuperController not ready");

            string uid = args["atom"].Value;
            if (string.IsNullOrEmpty(uid)) return Err("internal", "requires an 'atom'");
            Atom atom = sc.GetAtomByUid(uid);
            if (atom == null) return Err("item_missing", "no atom '" + uid + "' in the scene");
            DAZCharacterSelector dcs = null;
            try { dcs = atom.GetStorableByID("geometry") as DAZCharacterSelector; }
            catch (Exception) { }
            if (dcs == null)
                return Err("item_missing",
                    "atom '" + uid + "' has no 'geometry' storable, so it is not a Person and "
                    + "cannot wear anything");

            string item = args["item"].Value;
            if (string.IsNullOrEmpty(item))
                return Err("internal",
                    "requires an 'item': a package path like "
                    + "'Creator.Pack.1:/Custom/Clothing/Female/x/y.vam', or a built-in item's name");

            string kind = (args["kind"].Value ?? "").ToLowerInvariant();
            // G-037 item 6: a BUILT-IN item (no package) is named by its catalog uid, or by the
            // geometry toggle describe_atom lists for it ('hair:SimV2 Hair'). The toggle's prefix is
            // the kind; one that contradicts an explicit kind is a caller error, not a guess.
            string toggleKind = BuiltInToggleKind(item);
            if (toggleKind != null)
            {
                if (kind != "" && kind != toggleKind)
                    return Err("bad_request",
                        "'" + item + "' is a " + toggleKind + " toggle but kind is '"
                        + kind + "'; drop one of them");
                kind = toggleKind;
                item = item.Substring(toggleKind.Length + 1);
                if (item.Length == 0)
                    return Err("bad_request", "'" + toggleKind + ":' names no item");
            }
            if (kind == "") kind = "clothing";
            if (kind != "clothing" && kind != "hair")
                return Err("internal", "kind must be 'clothing' or 'hair', got '" + kind + "'");
            bool wantHair = kind == "hair";

            // Default TRUE: the overwhelmingly common call is "put this on". Absent means wear.
            bool worn = args["worn"] == null || args["worn"].Value == "" || _Truthy(args["worn"]);

            float timeout = WearLoadTimeoutSec;
            if (args["timeout"] != null && args["timeout"].Value != "")
                timeout = Mathf.Max(0.5f, Mathf.Min(120f, args["timeout"].AsFloat));

            string pkg = MountPackageFor(item);

            // Same single-flight lane as the mount, for the same reason: wearing MOUNTS, and two
            // concurrent mounts of one package race each other's recovery.
            if (!string.IsNullOrEmpty(pkg) && MountLaneBusy(pkg))
                return Err("queue_full",
                    "a mount of '" + pkg + "' is already running; wait for it and retry");

            var reply = new AsyncReply(this, requestId);
            _pendingReplies.Add(reply);
            if (!string.IsNullOrEmpty(pkg)) _mountsInFlight[LaneKey(pkg)] = Time.frameCount;
            Coroutine started = null;
            try
            {
                started = StartCoroutine(
                    WearItemCo(reply, atom, dcs, pkg, item, wantHair, worn, timeout,
                               _Truthy(args["enable"])));
            }
            catch (Exception e)
            {
                Logger.LogError("[vam-mcp] wear_item coroutine failed to start: " + e.Message);
            }
            if (started == null && !reply.Sent)
            {
                _pendingReplies.Remove(reply);
                if (!string.IsNullOrEmpty(pkg)) _mountsInFlight.Remove(LaneKey(pkg));
                return Err("internal", "could not be started (plugin host inactive)");
            }
            return AsyncPending;
        }

        IEnumerator WearItemCo(AsyncReply reply, Atom atom, DAZCharacterSelector dcs, string pkg,
                               string item, bool wantHair, bool worn, float timeout,
                               bool enable = false)
        {
            try
            {
                var content = new JSONClass();
                var failures = new List<string>();
                content["atom"] = atom.uid;
                content["item"] = item;
                content["kind"] = wantHair ? "hair" : "clothing";
                content["requestedWorn"].AsBool = worn;
                content["package"] = pkg;

                // 1. MOUNT AND RESOLVE, PAIRED. Not a convenience: mounts are NOT cumulative (live
                //    runs 2 and 3), so a caller who mounted a set of packages first and dressed the
                //    character afterwards would find all but the last one gone. Mounting HERE, per
                //    item, is the only shape that survives that -- and it is what the sibling's
                //    live-proven add-content does.
                var outcome = new MountOutcome { EnableUserDisabled = enable };
                if (!string.IsNullOrEmpty(pkg))
                {
                    yield return StartCoroutine(MountCoreCo(pkg, atom.uid, timeout, item, wantHair,
                                                            content, failures, outcome));
                }
                else
                {
                    outcome.Item = FindDynamicItem(dcs, wantHair, item);
                    outcome.Resolved = outcome.Item != null;
                }

                DAZDynamicItem di = outcome.Item;
                if (di == null)
                {
                    content["worn"].AsBool = false;
                    content["status"] = "item_not_found";
                    content["retryable"].AsBool = false;
                    // GENDER is named explicitly because it is a real and confusing cause, seen
                    // live: a MALE item on a FEMALE Person never enters her catalog at all, so it
                    // lands here looking exactly like a bad path. VaM syncs Custom/Clothing/Female/
                    // and .../Male/ separately, and a caller reading only "path is wrong" would
                    // check the path forever.
                    // When the package's own file list already said it lacks the item (B1), that
                    // precise reason is the answer; the list of likely causes would contradict it.
                    if (string.IsNullOrEmpty(pkg) && item.IndexOf(":/") < 0)
                    {
                        // G-037 item 6: a NAME, not a package path. Say what the catalog does hold
                        // that looks like it, and how to list it, instead of "the path is wrong".
                        content["candidates"] = CatalogCandidates(dcs, wantHair, item);
                        failures.Add("'" + item + "' is not a " + (wantHair ? "hair" : "clothing")
                            + " item in " + atom.uid + "'s catalog. A built-in item is named by its "
                            + "catalog uid: vam_core_describe_atom {atom, storable: 'geometry', "
                            + "category: 'bool', keyword} lists the '" + (wantHair ? "hair" : "clothing")
                            + ":<uid>' toggles (pass the uid, or the whole toggle name); 'candidates' "
                            + "are near matches. A package item is a path like "
                            + "'Creator.Pack.1:/Custom/Clothing/Female/x/y.vam'.");
                    }
                    else if (!content["notInPackage"].AsBool)
                        failures.Add("item '" + item + "' is not in " + atom.uid + "'s "
                            + (wantHair ? "hair" : "clothing") + " catalog, so it cannot be worn. "
                            + "Causes, in order of likelihood: the item is for the OTHER GENDER (a "
                            + "Male item never appears on a Female Person and vice versa); the path "
                            + "inside the .var is wrong; the package is not installed.");
                    FinishWear(content, failures, null, null);
                    reply.Send(Ok(content));
                    yield break;
                }
                // 2. Activate through VaM's OWN UI path: the geometry bool param, keyed by the
                //    item's REGISTERED uid. Not SetActiveClothingItem -- the sibling proved the
                //    bool param is what works for hair as well as clothing, because the registered
                //    uid is frequently creator metadata rather than the path we were given.
                //
                //    Wrapped in an ATTEMPT LOOP: an item that lands and then evaporates gets one
                //    re-mount and re-apply. See WearMaxAttempts for why one, and why this is a
                //    mitigation rather than a fix.
                string key = "";
                string activatedVia = "";
                bool viaBoolParam = false;
                bool settled = false;
                bool lastActive = false;   // B2: the item's last observed on/off in the wait
                bool droppedAfterApply = false;
                int attemptsUsed = 0;
                bool activationFailed = false;
                List<string> subs = new List<string>();
                string loadedBy = "";   // G-040: which signal said loaded (subStorables | ready)

                for (int attempt = 0; attempt < (worn ? WearMaxAttempts : 1); attempt++)
                {
                    attemptsUsed = attempt + 1;
                    // RE-MOUNT before re-applying. The item vanished because its package stopped
                    // being registered, so toggling it again on its own would have nothing to
                    // toggle.
                    if (attempt > 0 && !string.IsNullOrEmpty(pkg))
                    {
                        var remount = new MountOutcome { EnableUserDisabled = enable };
                        yield return StartCoroutine(MountCoreCo(pkg, atom.uid, timeout, item,
                                                                wantHair, content, failures,
                                                                remount));
                        if (remount.Item != null) di = remount.Item;
                    }

                    key = (wantHair ? "hair:" : "clothing:") + di.uid;
                    string toggleErr;
                    bool toggled = TryActivate(dcs, di, wantHair, worn, out activatedVia,
                                               out toggleErr);
                    viaBoolParam = activatedVia == "boolParam";
                    if (!toggled)
                    {
                        failures.Add("could not toggle '" + key + "': "
                            + (toggleErr ?? "unknown reason"));
                        activationFailed = true;
                        break;
                    }

                    // 3. WAIT FOR THE MESH, and judge by its sub-storables rather than by the
                    //    toggle. A bool going true says the request landed; it says nothing about
                    //    whether the asset instantiated, which is the thing a caller actually wants
                    //    and the thing a screenshot would show.
                    float t0 = Time.realtimeSinceStartup;
                    settled = false;
                    while (Time.realtimeSinceStartup - t0 < timeout)
                    {
                        subs = ItemSubStorables(atom, di);
                        // The catalog's view, not the item object's. See WornAccordingToCatalog. If
                        // the catalog has no param for this item -- the native-activation path --
                        // it cannot answer, and the item object is all there is.
                        // WHICH VIEW IS AUTHORITATIVE IS DECIDED BY HOW WE ACTIVATED, not by
                        // whether the catalog happens to answer. Falling back to the item object
                        // whenever the catalog goes quiet would REINSTATE the live bug: the catalog
                        // going quiet is exactly the failure. If we activated through the bool
                        // param, the catalog owns the answer and its silence means NOT worn. Only
                        // the native path -- where VaM registered no param at all -- has nothing
                        // else to consult.
                        bool active = viaBoolParam
                            ? WornAccordingToCatalog(dcs, key)
                            : ItemObjectActive(di);
                        // WEARING waits for the mesh: active AND its material/sim storables
                        // registered.
                        //
                        // REMOVING waits only for `active` to go false. I originally required the
                        // sub-storables to disappear too -- "the same observable read the other way
                        // round" -- but that was an ASSERTION, not a measurement: VaM may well keep
                        // an item's materials registered after deactivation (caching them so a
                        // re-wear is instant), in which case that condition could NEVER be met and
                        // every removal would burn the full timeout and report failure for an item
                        // correctly taken off. `di.active` is the direct, unambiguous observable of
                        // deactivation, so removal is judged by it alone until the teardown
                        // behaviour is measured live.
                        lastActive = active;
                        if (worn ? (active && WearLoaded(di, subs, out loadedBy)) : !active)
                        {
                            settled = true;
                            break;
                        }
                        yield return new WaitForEndOfFrame();
                    }
                    content["waitedForMeshSec"].AsFloat = Time.realtimeSinceStartup - t0;
                    if (!(settled && worn)) break;

                    // 4. HOLD IT, and keep watching. Measured live: an item can satisfy every load
                    //    signal -- active in the catalog, material and sim sub-storables registered
                    //    -- and be GONE seconds later. Twice, with a 0.33s re-check, this op
                    //    reported worn/status=worn/complete with BOTH views agreeing and no
                    //    failures, while the render showed nothing and the next call disagreed. A
                    //    signal that can evaporate right after being read is not a completion
                    //    signal until it has been watched for longer than the thing that kills it.
                    float h0 = Time.realtimeSinceStartup;
                    bool held = true;
                    while (Time.realtimeSinceStartup - h0 < WearHoldSec)
                    {
                        for (int i = 0; i < WearReverifyFrames; i++)
                            yield return new WaitForEndOfFrame();
                        List<string> nowSubs = ItemSubStorables(atom, di);
                        bool stillActive = viaBoolParam
                            ? WornAccordingToCatalog(dcs, key)
                            : ItemObjectActive(di);
                        string holdBy;
                        if (!(stillActive && WearLoaded(di, nowSubs, out holdBy)))
                        {
                            held = false;
                            subs = nowSubs;
                            break;
                        }
                    }
                    content["reverified"].AsBool = held;
                    content["heldForSec"].AsFloat = Time.realtimeSinceStartup - h0;
                    if (held) break;
                    droppedAfterApply = true;
                    settled = false;
                }

                content["paramKey"] = key;
                content["activatedVia"] = activatedVia;
                content["resolvedUid"] = di.uid ?? "";
                content["loadPath"] = di.dynamicRuntimeLoadPath ?? "";
                content["attempts"].AsInt = attemptsUsed;
                // Reported so a caller -- and the evidence file -- can tell a clean wear from one
                // that only survived because it was retried, without inferring it from timings.
                content["droppedAfterApply"].AsBool = droppedAfterApply;
                content["retriedAfterDrop"].AsBool = attemptsUsed > 1;
                if (activationFailed)
                {
                    content["worn"].AsBool = false;
                    content["status"] = "activation_failed";
                    FinishWear(content, failures, di, null);
                    reply.Send(Ok(content));
                    yield break;
                }
                if (droppedAfterApply && !settled)
                {
                    failures.Add("'" + item + "' loaded and then DISAPPEARED within " + WearHoldSec
                        + "s, on each of " + attemptsUsed + " attempt(s). Something unregistered "
                        + "its package underneath it. THE CAUSE IS NOT KNOWN -- an earlier theory "
                        + "blaming a package refresh was tested and refuted. What live testing does "
                        + "show: only the FIRST wear of a session has ever failed this way, so "
                        + "simply trying again usually works.");
                }

                bool nowActive = viaBoolParam
                    ? WornAccordingToCatalog(dcs, key)
                    : ItemObjectActive(di);
                content["itemActive"].AsBool = nowActive;
                content["verifiedBy"] = viaBoolParam ? "catalog" : "itemObject";
                content["catalogKnowsParam"].AsBool = CatalogKnowsParam(dcs, key);
                // Reported separately so a future disagreement between the two views is VISIBLE in
                // the evidence rather than having to be re-derived from a failed run.
                bool itemObjectSaysActive = ItemObjectActive(di);
                content["itemObjectActive"].AsBool = itemObjectSaysActive;
                content["catalogAndItemAgree"].AsBool = nowActive == itemObjectSaysActive;
                content["worn"].AsBool = settled && worn;
                // G-040: VaM's own load-complete flag, and the signal that settled the wear.
                content["itemReady"].AsBool = di.ready;
                if (settled && worn) content["loadedBy"] = loadedBy;
                // B2 (measured live 2026-11-16): an item that is ON but registered no material
                // storable is either still loading or one that has none at all (decal-like items,
                // e.g. Molmark DripDrop). The two look identical here -- and the item's skin is no
                // tiebreak, it exists the frame the item activates -- so the verdict stays a timeout
                // and the failure names both possibilities instead of only "raise the timeout".
                // Not after a DROP: an item whose materials appeared and then vanished demonstrably
                // has some (bridge review 2026-11-16, I3).
                bool activeWithoutMaterials = worn && !settled && !droppedAfterApply && lastActive
                    && subs.Count == 0;
                content["activeWithoutMaterials"].AsBool = activeWithoutMaterials;
                if (!settled)
                {
                    failures.Add(worn
                        ? ("'" + item + "' was activated but its mesh never finished loading within "
                           + timeout + "s (itemActive=" + nowActive + ", subStorables="
                           + subs.Count + ") -- raise 'timeout' for a heavy item"
                           + (activeWithoutMaterials
                               ? ". It IS on, and has registered no material storable: either it is "
                                 + "still loading, or it is an item (decal-like ones) that has none "
                                 + "at all -- if it has none, a longer timeout will not help; check "
                                 + "vam_core_worn_items or a screenshot"
                               : ""))
                        : ("'" + item + "' was deactivated but its storables are still present after "
                           + timeout + "s"));
                }
                bool vanished = content["reverified"] != null
                    && content["reverified"].Value != "" && !_Truthy(content["reverified"]);
                content["status"] = settled
                    ? (worn ? (failures.Count > 0 ? "partial" : "worn") : "removed")
                    : (vanished ? "dropped_after_load" : "load_timeout");
                content["retryable"].AsBool = !settled;   // a timeout IS worth retrying; a miss is not
                if (!settled && worn)
                {
                    // So a retry does not have to re-derive the number by string-parsing our own
                    // failure text. It waited the whole budget, so the budget was too small.
                    content["suggestedTimeout"].AsFloat = Mathf.Min(120f, timeout * 2f);
                }
                // `worn` answers "is it ON THE BODY", and NOTHING else -- deliberately. Folding the
                // failure count into it (as a reviewer proposed) would report worn=false for an item
                // plainly visible on the character, which is the worse lie and exactly the
                // name-does-not-match-behaviour class of bug this project has shipped before. A
                // wear can legitimately succeed while a mount diagnostic failed: that is
                // status="partial", and `complete` is the field that means "everything worked".
                content["wornMeans"] =
                    "the item is on the body; check 'complete'/'failures' for anything else that "
                    + "went wrong, and note CLOTH MAY STILL BE SETTLING -- use the screenshot "
                    + "'settle' argument before judging a render.";
                FinishWear(content, failures, di, subs);
                reply.Send(Ok(content));
            }
            finally
            {
                if (!string.IsNullOrEmpty(pkg)) _mountsInFlight.Remove(LaneKey(pkg));
                reply.Send(Err("internal", "ended without producing a result"));
            }
        }

        // G-037 item 6: "hair:X" / "clothing:X" -- a geometry toggle name, as describe_atom lists
        // it -- gives its kind; anything with a package separator is a path, not a toggle.
        // Whatever follows (review I5): describe_atom lists a PACKAGE item as 'clothing:<uid>' too,
        // and its uid is often a path. A package uid can never be 'clothing' or 'hair' (it is
        // Creator.Name.Version), so the prefix is unambiguous -- except 'hair:/...' with nothing
        // before the slash, which is no item at all and is left alone.
        static string BuiltInToggleKind(string item)
        {
            if (string.IsNullOrEmpty(item)) return null;
            if (item.StartsWith("clothing:", StringComparison.OrdinalIgnoreCase)
                && !item.StartsWith("clothing:/", StringComparison.Ordinal)) return "clothing";
            if (item.StartsWith("hair:", StringComparison.OrdinalIgnoreCase)
                && !item.StartsWith("hair:/", StringComparison.Ordinal)) return "hair";
            return null;
        }

        const int MaxWearCandidates = 10;

        // Near matches for a name that is not in the catalog: uid or display name containing it,
        // case-insensitively. Their UIDS, which is what wear (and the toggle) takes.
        static JSONArray CatalogCandidates(DAZCharacterSelector dcs, bool hair, string name)
        {
            var arr = new JSONArray();
            DAZDynamicItem[] src = null;
            try { src = hair ? (DAZDynamicItem[])dcs.hairItems : (DAZDynamicItem[])dcs.clothingItems; }
            catch (Exception) { }
            if (src == null || string.IsNullOrEmpty(name)) return arr;
            string want = name.ToLowerInvariant();
            for (int i = 0; i < src.Length && arr.Count < MaxWearCandidates; i++)
            {
                DAZDynamicItem di = src[i];
                if (di == null) continue;
                string uid = di.uid ?? "";
                string display = di.displayName ?? "";
                if (uid.ToLowerInvariant().IndexOf(want) >= 0
                    || display.ToLowerInvariant().IndexOf(want) >= 0)
                    arr.Add(new JSONData(uid));
            }
            return arr;
        }

        // Common tail: the recolour targets and the composite verdict.
        static void FinishWear(JSONClass content, List<string> failures, DAZDynamicItem di,
                               List<string> subs)
        {
            var arr = new JSONArray();
            var colourable = new JSONArray();
            if (subs != null)
                for (int i = 0; i < subs.Count; i++)
                {
                    arr.Add(new JSONData(subs[i]));
                    // MATERIAL storables only. subStorables is a MIXED bag -- it also holds the
                    // item's physics (Sim / Sim2) storables, which have no 'Diffuse Color', so a
                    // caller told to "use one of subStorables" could pick one and get a flat
                    // item_missing back. Handing back the colourable subset separately means the
                    // recolour handoff cannot be got wrong (agent-operator review).
                    if (subs[i].Contains("Material")) colourable.Add(new JSONData(subs[i]));
                }
            // Handed back explicitly because they are the ONLY way a caller can recolour: these are
            // the storable ids to pass to set_param. Without them an agent would have to guess a
            // naming convention that varies per creator.
            content["subStorables"] = arr;
            content["recolourTargets"] = colourable;
            content["recolourWith"] =
                "vam_core_set_param on a recolourTargets entry, param 'Diffuse Color', "
                + "value '#RRGGBB'. Other params on the same storable: 'Specular Color', "
                + "'Subsurface Color', plus float knobs (Gloss, Alpha Adjust); Diffuse alone can "
                + "look flat next to the original.";
            var failed = new JSONArray();
            for (int i = 0; i < failures.Count; i++) failed.Add(new JSONData(failures[i]));
            content["failures"] = failed;
            content["complete"].AsBool = failures.Count == 0;
        }

        // ---- P3-13: find a morph by NAME or REGION -------------------------------------------
        //
        // WHY A LIVE OP RATHER THAN THE OFFLINE INDEX. content_index already catalogues 57,852
        // packaged .vmi files, and using that here would have been the obvious reuse -- but VaM's
        // BUILT-IN morphs ship with the game, not in any .var, so an index-only search cannot see
        // the several thousand morphs most looks actually use. The sibling learned this and says so
        // in its own find-morph help ("BUILT-IN morphs won't appear ... for live discovery use
        // live-list-morphs"). The Person's morph banks ARE the namespace, so that is what we read.
        //
        // WHY NOT ENUMERATE. P1-27 deliberately made describe_atom report complete:false for
        // geometry instead of dumping ~10k morphs at an agent. This is the bounded answer to the
        // same problem: a query plus a hard cap, with the PRE-CAP match count reported so "narrow
        // your search" is distinguishable from "that is everything".
        JSONNode FindMorphsOp(JSONNode args)
        {
            var sc = SuperController.singleton;
            if (sc == null) return Err("indeterminate", "SuperController not ready");
            string uid = args["atom"].Value;
            if (string.IsNullOrEmpty(uid)) return Err("bad_request", "'atom' is required");
            var atom = sc.GetAtomByUid(uid);
            if (atom == null) return Err("not_found", "atom not found: " + uid);
            var dcs = atom.GetStorableByID("geometry") as DAZCharacterSelector;
            if (dcs == null)
                return Err("not_found", "atom '" + uid + "' has no geometry storable (not a Person?)");

            string rawQuery = args["keyword"].Value ?? "";
            string query = rawQuery.ToLowerInvariant();
            // P8-06: the WHOLE name or uid, case-insensitively. A substring search for a known name
            // returns its look-alikes too ("Brow Height Left"), unordered and capped.
            bool exact = _Truthy(args["exact"]);
            if (exact && query.Length == 0)
                return Err("bad_request", "exact needs a 'keyword'");
            string region = (args["region"].Value ?? "").ToLowerInvariant();
            bool activeOnly = _Truthy(args["activeOnly"]);
            int cap = args["limit"].AsInt;
            if (cap <= 0) cap = 25;
            if (cap > MaxMorphResults) cap = MaxMorphResults;
            // P1-13 (d), G-008: page through every match by skipping the first `offset` of them.
            // The order is the banks' own (bank1, bank2, bank3, otherGender, each in list order),
            // stable between calls unless VaM rebuilds a bank -- a demand-loaded package morph can
            // join one -- so a full pass is consistent only while nothing loads mid-pass.
            int offset = args["offset"].AsInt;
            if (offset < 0) return Err("bad_request", "'offset' must be 0 or more");

            var banks = new DAZMorphBank[]
            {
                dcs.morphBank1, dcs.morphBank2, dcs.morphBank3, dcs.morphBank1OtherGender
            };
            var bankNames = new string[] { "bank1", "bank2", "bank3", "otherGender" };

            var arr = new JSONArray();
            var seen = new HashSet<string>();
            int matched = 0;
            for (int bi = 0; bi < banks.Length; bi++)
            {
                DAZMorphBank bank = banks[bi];
                if (bank == null) continue;
                // The candidates: the bank's loaded morphs, and -- for an exact search -- what VaM's
                // own lookups RETURN (P8-11 review I3, IL). A demand-loaded package morph is in no
                // list until VaM rebuilds `morphs` later (CleanDemandActivatedMorphs), but both its
                // uid and its display-name index hold it, and the lookup activates it. So the RETURN
                // VALUE is the only handle on it -- walking `morphs` after the call cannot see it.
                // Names are not unique: VaM's name index keeps the FIRST morph of a name, so a
                // same-named morph in another package may answer instead (the reply gives the uid).
                var pool = new List<DAZMorph>();
                if (bank.morphs != null) pool.AddRange(bank.morphs);
                if (exact)
                {
                    DAZMorph byUid = null, byName = null;
                    try { byUid = bank.GetMorphByUid(rawQuery); } catch (Exception) { }
                    try { byName = bank.GetMorphByDisplayName(rawQuery); } catch (Exception) { }
                    if (byUid != null && !pool.Contains(byUid)) pool.Add(byUid);
                    if (byName != null && !pool.Contains(byName)) pool.Add(byName);
                }
                for (int mi = 0; mi < pool.Count; mi++)
                {
                    DAZMorph m = pool[mi];
                    if (m == null) continue;
                    string display = m.resolvedDisplayName ?? "";
                    // VaM pre-computes the lowercased name, so filtering costs no allocation per
                    // morph -- this loop runs over ~10k entries on every call.
                    string lower = m.lowerCaseResolvedDisplayName ?? display.ToLowerInvariant();
                    string morphUid = m.uid ?? "";
                    if (exact)
                    {
                        if (lower != query && morphUid.ToLowerInvariant() != query) continue;
                    }
                    else if (query.Length > 0
                        && lower.IndexOf(query) < 0
                        && morphUid.ToLowerInvariant().IndexOf(query) < 0) continue;
                    string rg = m.resolvedRegionName ?? "";
                    if (region.Length > 0 && rg.ToLowerInvariant().IndexOf(region) < 0) continue;
                    float val = m.jsonFloat != null ? m.jsonFloat.val : m.morphValue;
                    if (activeOnly && Mathf.Abs(val) < MorphActiveEpsilon) continue;
                    // The same morph appears in more than one bank; a caller does not want it twice.
                    if (morphUid.Length > 0 && !seen.Add(morphUid)) continue;
                    matched++;
                    if (matched <= offset || arr.Count >= cap) continue;

                    var e = new JSONClass();
                    e["uid"] = morphUid;
                    e["displayName"] = display;
                    e["region"] = rg;
                    e["bank"] = bankNames[bi];
                    e["min"].AsFloat = m.min;
                    e["max"].AsFloat = m.max;
                    e["value"].AsFloat = val;
                    e["poseControl"].AsBool = m.isPoseControl;
                    // THE NAME set_param ACTUALLY WANTS, taken from the registered storable rather
                    // than guessed from the display name. The acceptance for this task is that a
                    // returned name round-trips through set_param, and displayName is NOT reliably
                    // that name -- reporting the storable's own name makes the round trip a fact
                    // instead of a hope. Empty means the morph has no registered float param yet,
                    // which is the honest answer rather than a name that will not resolve.
                    e["paramName"] = m.jsonFloat != null ? (m.jsonFloat.name ?? "") : "";
                    e["settable"].AsBool = m.jsonFloat != null;
                    // BUILT-IN vs PACKAGED. A built-in morph has no package, and that is the
                    // distinction that decides whether the offline index could have found it.
                    string pkg = m.packageUid ?? "";
                    e["package"] = pkg;
                    e["builtIn"].AsBool = pkg.Length == 0;
                    arr.Add(e);
                }
            }

            var content = new JSONClass();
            content["atom"] = uid;
            content["morphs"] = arr;
            content["returned"].AsInt = arr.Count;
            content["matched"].AsInt = matched;
            content["offset"].AsInt = offset;
            // "capped" = more matches lie BEYOND this page, and nextOffset is where they start. A
            // page that ends the list has neither, so a pager stops on its absence.
            int through = offset + arr.Count;
            content["capped"].AsBool = matched > through;
            if (matched > through) content["nextOffset"].AsInt = through;
            // Only an exact search can say "this is THE morph"; a substring one never claims it.
            if (exact) content["unique"].AsBool = matched == 1;
            content["storable"] = "geometry";
            return Ok(content);
        }

    }
}
