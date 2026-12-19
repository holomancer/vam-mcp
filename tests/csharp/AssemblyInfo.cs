// The Unity stub's state is STATIC and process-global -- SuperController.singleton,
// Application.dataPath, Screen dimensions, the pixel source -- exactly as it is inside a real Unity
// process, where there is one game and one main thread. xunit parallelises test CLASSES by default,
// so without this the collections stomp each other's world: one test's torn-down singleton lands
// mid-way through another's capture.
//
// Serialising is the honest fix rather than a workaround: the plugin runs its ops one at a time on
// that main thread, so tests running them concurrently would simulate something that cannot occur.
using Xunit;

[assembly: CollectionBehavior(DisableTestParallelization = true)]
