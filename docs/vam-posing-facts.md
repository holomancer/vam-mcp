# VaM posing facts

What a VaM Person actually does when you pose it. The numbers were measured in VaM 1.22.0.13; expect
the same behaviour, not the same millimetres, on another Person or pose.

To find which storable holds a param, use `vam_core_describe_atom {atom, keyword}` with no `storable`.
It searches param names and returns `{storable, param}` pairs.

## Storables worth knowing

- **`AtomControl`**
  - Params: `freezePhysics`, `collisionEnabled`, `on`, `hidden`.
  - Actions: `ResetPhysics`, `IsolateEditAtom`.
  - Freeze, write the targets, then unfreeze, and the whole pose applies at once. `vam_core_pose_apply`
    does this sequence for you.
- **`AllJointsControl`**
  - Params: `springPercent`, `damperPercent`, `maxVeloctiy` (sic, VaM's own spelling).
  - Actions: `SetAllJoints*` and `SetOnlyKeyJoints*`, which apply state, spring, damper and velocity
    presets.

## Fingers

- **Mode:** `<Side>HandControl.fingerControlMode` is `Morphs` (default) or `JSONParams`. Set it to
  `JSONParams` to drive individual joints.
- **Params:** 25 per hand, on `<Side>HandFingerControl`, in **degrees**:
  - `<finger>ProximalBend`, `ProximalSpread`, `ProximalTwist`, `MiddleBend`, `DistalBend`;
  - the thumb is included.
- **Physics:** finger rigidbodies can report a velocity they never act on: `rIndex2` can read a
  constant 2.72 deg/s while zoom shots 10 s apart are identical. Never judge "still" from a reported
  velocity; measure displacement.

## A fresh Person moves on its own

These are ON by default, so the face and eyes change between your reads:

- `AutoExpressions`;
- `AutoJawMouthMorph`;
- `EyelidControl.blinkEnabled`;
- `EyelidControl.eyelidLookMorphsEnabled`.

`Eyes.lookMode` defaults to `Player`, so the eyes follow the camera. Turn these off before comparing
face states.

## Controllers are springs, not welds

- **A held controller gives way.** Moving the hip 10 cm moves the held hands and feet by at most
  1.3 mm, but drags the held chest 22 mm. Without a floor collider, held feet sink 1.5 cm.
- **Hold springs are ordinary params on the controller's own storable**, for example
  `chestControl.holdRotationSpring`. A 15 deg chest lean reaches 17% of its target with the default
  spring and 61% with 1000 set inside the same `vam_core_pose_apply` call.
- **Masses are coarse.** Every controller has a `mass` param: hip 4, chest/pelvis/thigh 2,
  head = hand = foot = 1.
- **Moving the root `control` carries a posed standing body**, but not evenly: a 0.199 m root shift
  moves the foot bodies 0.052 to 0.2515 m.
- **Knee and elbow controllers** are `positionState=Off` by default (IK hints). A write to them is
  ignored and reads back as if it worked.

## Anatomy, not handles

Measure contact and grounding on anatomy bodies (`vam_core_list_body_parts`), never on controller
handles.

- **Soles are the 14 foot bodies:** `{l,r}Foot`, `{l,r}Toe`, `{l,r}BigToe`, `{l,r}SmallToe1-4`.
- **The handle bodies are different:** `{l,r}FootControl`, `{l,r}FootLink`, `{l,r}ToeControl`. Their
  colliders reach about 0.1 m below the soles, so grounding on them lifts a person about 0.2 m
  too high.
- **Male-only bodies are inactive on a female Person:** `Gen1`, `Gen2`, `Gen3`, `Testes`. They read
  (0,0,0). `vam_core_pose_snapshot` marks them `active:false`.
- **The `head` body part sits at the jaw**, not the crown.
