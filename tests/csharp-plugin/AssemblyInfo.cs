// SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
// As in tests/csharp: the Unity stub's state (SuperController.singleton) is static and
// process-global, as it is inside one real VaM. xunit runs test CLASSES in parallel by default, so
// the library's tests and the sample's would replace each other's singleton mid-test. A
// single-threaded game plugin is tested serially.
using Xunit;

[assembly: CollectionBehavior(DisableTestParallelization = true)]
