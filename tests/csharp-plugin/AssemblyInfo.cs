// SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
// As in tests/csharp: the Unity stub's state (SuperController.singleton) is static and
// process-global, as it is inside one real VaM. xunit runs test CLASSES in parallel by default, so
// the library's tests and the sample's stomped each other's singleton (found: a nudge test that
// passed alone and failed in the full run). A single-threaded game plugin is tested serially.
using Xunit;

[assembly: CollectionBehavior(DisableTestParallelization = true)]
