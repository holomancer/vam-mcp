# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""Audio target CLASSIFICATION (P1-13; D-048). Pure logic: it never plays, mutes or reads anything.

D-048 (2026-11-15, applying D-047 "the client is the gate"): audio OUTPUT state -- a mute flag, a
volume, an audio device -- is changed only by `vam_core_audio_output`, so a user's MCP client can
gate "change my sound" on its own; every other write route refuses it with a pointer
(`CoreDispatcher._authorize_op`). The server no longer decides whether an unmute or a louder volume
is allowed: D-029's hard-block and master-volume direction check, and D-038's operator switch
(VAM_MCP_BLOCK_AUDIO_OUTPUT), are gone. Playing a clip stays an ordinary control.

Detection is deliberately LIBERAL about what is audio: over-detecting only routes MORE writes to the
audio tool. LIMIT (review CONTENT-1, unchanged): a plugin whose audio action is arbitrarily named
(`Speak`, `Emit`) has no audio token, so name-keyed detection cannot see it.
"""

from __future__ import annotations

import re
from enum import StrEnum, auto
from typing import Any


class AudioEffect(StrEnum):
    """The kind of audio-affecting target detected."""

    PLAYBACK = auto()  # AudioSource / playClip / scene audio trigger
    PLUGIN_AUDIO = auto()  # VAMMoan / AudioMate / an audio-playing MVRScript
    MASTER_VOLUME = auto()  # a master-volume write (output state)
    UNMUTE = auto()  # clearing a mute flag (output state)
    DEVICE_REENABLE = auto()  # re-enabling an audio device (output state)


_OFF_STRINGS = frozenset({"false", "0", "off", "no", "disabled"})


def _is_explicitly_off(value: Any) -> bool:
    """True ONLY when ``value`` explicitly represents off/false/zero - NOT for ``None`` (unknown).

    ``bool`` is checked before ``int`` (``isinstance(True, int)`` is True in Python), and numeric
    ``0``/``0.0`` count as off so a ``muted = 0`` write is not mistaken for non-off (MAJOR-1).
    """
    if value is True:
        return False
    if value is False:
        return True
    if isinstance(value, (int, float)):
        return value == 0
    return isinstance(value, str) and value.strip().lower() in _OFF_STRINGS


def detect_audio_effect(storable: str, param: str | None, value: Any = None) -> AudioEffect | None:
    """Classify a (storable, param/action) target as audio-affecting, else ``None`` (liberal)."""
    s = storable.strip().lower()
    p = (param or "").strip().lower()
    text = f"{s} {p}"
    # 1. Blocklist (hard-blocked) - checked first so it dominates.
    if "unmute" in text:
        return AudioEffect.UNMUTE
    # A mute flag being cleared (or an UNKNOWN value we must treat as a possible clear) = unmute.
    if "mute" in text and (value is None or _is_explicitly_off(value)):
        return AudioEffect.UNMUTE
    if "mastervolume" in text or ("volume" in p and "master" in s):
        return AudioEffect.MASTER_VOLUME  # any master-volume write (raise is indistinguishable)
    # Re-enabling a device is hard-blocked; unknown value fails CLOSED here (detect), only an
    # EXPLICIT disable is let through (just quiets things) - fixes the MAJOR-2 asymmetry.
    if ("audiodevice" in text or "enableaudio" in text) and not _is_explicitly_off(value):
        return AudioEffect.DEVICE_REENABLE
    # 2. Playback / plugin audio -> gated under `audio`.
    if "vammoan" in text or "audiomate" in text or "moan" in text:
        return AudioEffect.PLUGIN_AUDIO
    if "audiosource" in s or "audioclip" in text or "playclip" in p or "playnow" in p:
        return AudioEffect.PLAYBACK
    # A volume write on any audio/sound storable is playback-adjacent (raising from 0 = unmuting).
    if "volume" in p and ("audio" in s or "sound" in s):
        return AudioEffect.PLAYBACK
    if "audio" in s and ("play" in p or "trigger" in p):
        return AudioEffect.PLAYBACK  # a scene audio trigger
    return None


#: PM-3a (D-048): the effects that are output state whatever the param is called.
_ALWAYS_OUTPUT_STATE: frozenset[AudioEffect] = frozenset(
    {AudioEffect.MASTER_VOLUME, AudioEffect.UNMUTE, AudioEffect.DEVICE_REENABLE}
)


#: A storable or param word that says it is sound, for a volume no effect was detected on.
_AUDIO_WORDS: frozenset[str] = frozenset(
    {"audio", "sound", "voice", "music", "moan", "breath", "speech", "master"}
)
_AUDIO_STORABLE_TOKENS: tuple[str, ...] = (
    "audio",
    "sound",
    "voice",
    "music",
    "moan",
    "breath",
    "speech",
)
_MUTE = re.compile(r"mut(e|ed|es|ing)")
#: Words that CONTAIN a mute spelling but are not one (PM-3 review M-6/M-7).
_NOT_MUTE: tuple[str, ...] = ("commut", "transmut", "permut", "mutex")
#: A body or morph word: a "Breast Volume" is a size, not sound (review M-7).
_BODY_WORDS: frozenset[str] = frozenset(
    {
        "breast",
        "breasts",
        "glute",
        "glutes",
        "butt",
        "belly",
        "penis",
        "testicle",
        "nipple",
        "areola",
    }
)


def _is_mute_word(w: str) -> bool:
    """mute / muted / unmute / ismuted / muteall / audiomute -- but not commute or mutex."""
    return bool(_MUTE.search(w)) and not any(x in w for x in _NOT_MUTE)


def _is_level_word(w: str) -> bool:
    """volume / mastervolume / loudness -- but not volumetric."""
    return w in ("volume", "volumes", "loudness") or w.endswith("volume")


def _words(text: str) -> list[str]:
    """Lower-case words of a param name: camelCase and any non-alphanumeric split it."""
    spaced = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", text)
    return [w for w in re.split(r"[^a-z0-9]+", spaced.lower()) if w]


#: Public names for the word helpers, shared with the UI label guard (refusal audit phase 4).
BODY_WORDS = _BODY_WORDS
is_mute_word = _is_mute_word
audio_words = _words


def is_output_state(storable: str, param: str | None, value: Any = None) -> bool:
    """Is this write audio OUTPUT state -- a mute flag, a volume, an audio device -- which only
    `vam_core_audio_output` may change (D-048), so a client can gate it on its own?

    - A MUTE word (mute, muted, unmute, ismuted, muteall...) or "silent" is output state on ANY
      storable, whatever the value: VaM reads every value but "true"/"1"/"yes" as false, so a `2`
      UN-mutes (review I1). "commute" and "mutex" are not mutes.
    - Switching sound itself ("Enable Audio", "Sound On") is output state.
    - A VOLUME is output state on a plugin's or an audio-named storable, or when the param itself
      names sound ("Breath Volume"); a "Breast Volume" MORPH on `geometry` is not (review I2).
    - An audio DEVICE switch is output state in either direction.
    Pitch and firing a clip are sound but not its level, so they stay ordinary controls (D-029).
    """
    effect = detect_audio_effect(storable, param, value)
    if effect in _ALWAYS_OUTPUT_STATE:
        return True
    words = _words(param or "")
    if any(_is_mute_word(w) for w in words) or any(w.startswith("silen") for w in words):
        return True
    s = storable.strip().lower()
    if "device" in words and ("audio" in words or "audio" in s):
        return True
    # "Enable Audio", "Sound On": switching sound itself on or off.
    if {"audio", "sound"} & set(words) and {"enable", "enabled", "disable", "on", "off"} & set(
        words
    ):
        return True
    audio_storable = effect is not None or any(token in s for token in _AUDIO_STORABLE_TOKENS)
    if "gain" in words and audio_storable:
        return True
    if not any(_is_level_word(w) for w in words) or _BODY_WORDS & set(words):
        return False
    return "plugin#" in s or audio_storable or any(w in _AUDIO_WORDS for w in words)


def is_audio_storable(storable: str) -> bool:
    """Does this storable look like sound (an AudioSource, a voice plugin)? A RESET of one restores
    its volume and mute to defaults, so it is output state as a whole (PM-3a review I4)."""
    s = storable.strip().lower()
    return detect_audio_effect(storable, None) is not None or any(
        token in s for token in _AUDIO_STORABLE_TOKENS
    )


def trigger_output_targets(payload: Any) -> list[tuple[str, str]]:
    """Every (receiver, receiverTargetName) pair in a storable's JSON -- VaM's trigger actions, at
    any depth -- that is audio output state. A trigger written through a restore and fired later is
    otherwise a route around the audio tool (PM-3a review I5)."""
    found: list[tuple[str, str]] = []
    stack: list[Any] = [payload]
    while stack:
        node = stack.pop()
        if isinstance(node, dict):
            target = node.get("receiverTargetName")
            if isinstance(target, str) and target:
                receiver = str(node.get("receiver", ""))
                if is_output_state(receiver, target, None):
                    found.append((receiver, target))
            stack.extend(node.values())
        elif isinstance(node, list):
            stack.extend(node)
    return found
