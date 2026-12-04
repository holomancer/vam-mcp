// The Unity stub's state is STATIC and process-global -- SuperController.singleton,
// Application.dataPath, Screen dimensions, the pixel source -- exactly as it is inside a real Unity
// process, where there is one game and one main thread. xunit parallelises test CLASSES by default,
// so without this the collections stomp each other's world: one test's torn-down singleton lands
// mid-way through another's capture. (Observed: 18 failures that all passed when run in isolation.)
//
// Serialising is the honest fix rather than a workaround. The subject under test is a single-threaded
// game plugin; running its tests concurrently would be simulating a situation that cannot occur.
using Xunit;

[assembly: CollectionBehavior(DisableTestParallelization = true)]
