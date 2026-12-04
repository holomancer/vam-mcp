# Recipe: check a contact from three orthogonal views (the dock check)

A single camera angle pins down only two of the three axes. In the prototype an object looked docked at
the lips from a profile view and was in fact beside the cheek; the top-down view showed it. So any
contact claim (a dock, a penetration, a hand on a hip) is checked from three orthogonal views, and
the top-down one is the reason the recipe exists.

This replaces a dock check in an earlier tool. It is one `vam_core_camera` call, and the bridge writes the
three views and one strip of them.

## 1. Find the contact point on the anatomy

Use the two body parts that should meet, never their control handles (a handle can sit 10 cm or a
metre off the body):

```
vam_core_list_body_parts {atom: "Girl", near: {x: ..., y: ..., z: ...}}
vam_core_list_body_parts {atom: "Guy",  near: {x: ..., y: ..., z: ...}}
```

Take the midpoint of the two parts' positions as the contact point `P`.

## 2. One view-set call

```json
{
  "mode": "view-set",
  "lookAt": P,
  "keyPoints": [P],
  "subjects": ["Girl", "Guy"],
  "angles": ["0/89", "90/7", "0/7"],
  "distance": 0.4,
  "path": "Saves/screenshots/dock/check.jpg",
  "includeUi": false
}
```

- `0/89` is top-down (pitch 89: the camera basis has no "up" at exactly 90).
- `90/7` and `0/7` are the two sides, from +X and from +Z, raised 7 degrees (the earlier tool's 0.12 rise).
- `distance` 0.4 m is a close-up; scale it with the subjects (`subjectScale` from any subject frame).
- `subjects` names both bodies, so neither one counts as an obstacle in front of the point.
- The reply's rows say what each view saw; the strip is at `path`, and each view beside it as
  `check_0_89.jpg`, `check_90_7.jpg`, `check_0_7.jpg`.

## 3. Read all three images

A row's `allVisible` says the camera had a line of sight to `P`. It does not say the contact is
right. Look at the images. Long loose hair hides a mouth or a groin from every angle: tie it up or
hide it for the check.

## 4. What the three views do not cover

- **A clip or a protrusion** (a tip through the skin) shows only from its own axis: add an angle
  along it, as `"<yaw>/<pitch>"` of that axis. An oblique view once read a poke-through as clean.
- **What must stay clear** as well as what must meet: a pelvis-to-tip distance can look right while
  her legs pass through his torso. Check the bodies that must not overlap with
  `vam_core_list_body_parts` too.
- **Contact moves.** Physics chatter swept a 1 cm window by about 2.7 cm in the prototype. Sample the
  distance over a few seconds (`vam_core_watch` mode `sample`) and report the range, not one read.
- **Name the landmark.** Different plugins compute different orifice points (9.5 cm apart once).
  Say which body part or plugin each measured point comes from.

The call is pinned by `tests/csharp/DockCheckRecipeTests.cs`, which runs exactly this call.
