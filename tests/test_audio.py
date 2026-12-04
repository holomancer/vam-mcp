"""Audio target CLASSIFICATION (P1-13; D-048). Verified by state only -- nothing plays audio.

D-048 removed the server-side audio decision (D-029's hard-block and master-volume direction check,
D-038's operator switch): what remains is classifying a target, so that audio OUTPUT state is
written only by `vam_core_audio_output` (tests/test_audio_output_tool.py).
"""

from __future__ import annotations

import pytest

from vam_mcp.audio import AudioEffect, detect_audio_effect, is_output_state

# --- detection ---------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "storable,param,expected",
    [
        ("Person#HeadAudioSource", "playNow", AudioEffect.PLAYBACK),
        ("SceneAudio", "playClip", AudioEffect.PLAYBACK),
        ("AudioSource", None, AudioEffect.PLAYBACK),
        ("plugin#0_VAMMoanPlugin", "startMoan", AudioEffect.PLUGIN_AUDIO),
        ("plugin#1_AudioMate", "play", AudioEffect.PLUGIN_AUDIO),
        ("UserPreferences", "masterVolume", AudioEffect.MASTER_VOLUME),
        ("UserPreferences", "unmute", AudioEffect.UNMUTE),
    ],
)
def test_detects_audio_affecting_targets(
    storable: str, param: str | None, expected: AudioEffect
) -> None:
    assert detect_audio_effect(storable, param) is expected


def test_non_audio_target_is_not_detected() -> None:
    assert detect_audio_effect("Person", "scale") is None
    assert detect_audio_effect("Person#control", "position") is None


@pytest.mark.parametrize("off_value", [False, "false", "0", "off", 0, 0.0, None])
def test_setting_mute_off_is_an_unmute(off_value: object) -> None:
    # Any off representation - incl. int 0 (MAJOR-1) and unknown None (fail-safe) - is an unmute.
    assert detect_audio_effect("MasterAudio", "muted", value=off_value) is AudioEffect.UNMUTE


def test_setting_mute_on_is_not_an_UNMUTE() -> None:
    # Muting is not an un-mute -- but it is still output state (is_output_state, below).
    assert detect_audio_effect("MasterAudio", "muted", value=True) is None
    assert detect_audio_effect("MasterAudio", "muted", value=1) is None  # int truthy = muting


def test_re_enabling_an_audio_device_fails_closed_on_unknown_value() -> None:
    d = detect_audio_effect  # brevity
    assert d("AudioDeviceManager", "enableAudioDevice", value=True) is AudioEffect.DEVICE_REENABLE
    # MAJOR-2: an unknown value must fail CLOSED (detect), not slip through.
    assert d("AudioDeviceManager", "enableAudioDevice", value=None) is AudioEffect.DEVICE_REENABLE
    # only an EXPLICIT disable is let through (it just quiets things)
    assert d("AudioDeviceManager", "enableAudioDevice", value=False) is None


def test_per_source_volume_write_is_gated_as_playback() -> None:
    # MINOR-1: raising a per-source volume from 0 is effectively unmuting a source.
    assert detect_audio_effect("SceneAudio", "volume", value=0.8) is AudioEffect.PLAYBACK
    assert detect_audio_effect("SoundManager", "volume") is AudioEffect.PLAYBACK


# --- PM-3a (D-048): what counts as audio OUTPUT state -------------------------------------------


@pytest.mark.parametrize(
    ("storable", "param", "value"),
    [
        ("HeadAudioSource", "volume", 0.8),  # an AudioSourceControl's volume
        ("HeadAudioSource", "mute", True),  # muting is output state too
        ("MasterAudio", "muted", True),  # ...even where no playback effect is detected
        # Review I1: the bridge reads any value but "true"/"1"/"yes" as FALSE, so `2` on a mute
        # param UN-mutes in VaM. A mute param is output state whatever the storable or value.
        ("plugin#0_SpeechPlugin", "mute", 2),
        ("plugin#0_SpeechPlugin", "mute", "nah"),
        ("plugin#0_SpeechPlugin", "isMuted", ""),
        # Review I2: audio plugins whose storable carries no audio word.
        ("plugin#0_MacGruber.LifeXXL", "Breath Volume", 1.0),
        ("plugin#0_VamTimeline.AtomPlugin", "Audio Volume", 1.0),
        ("plugin#0_Creator.Thing", "Volume", 0.5),  # a plugin's bare volume, no audio word at all
        # PM-3 review M-6: mute words with no separator, and synonyms.
        ("plugin#0_X", "muteall", True),
        ("plugin#0_X", "ismuted", 2),
        ("plugin#0_X", "audiomute", "2"),
        ("plugin#0_X", "Enable Audio", True),
        ("plugin#0_X", "Sound On", True),
        ("plugin#0_X", "Silent", True),
        ("plugin#0_X", "Loudness", 0.5),
        ("HeadAudioSource", "gain", 1.0),
        ("HeadAudioSource", "mute", False),  # ...and so is un-muting
        ("plugin#0_VAMMoan", "Voice volume", 0.5),  # a voice plugin's output level
        ("MasterAudio", "masterVolume", 0.2),
        ("SoundSettings", "unmute", None),
        ("CoreControl", "enableAudioDevice", True),
        ("CoreControl", "enableAudioDevice", False),  # DISABLING a device is output state too
        ("CoreControl", "Audio Device", "Speakers"),  # CHOOSING an output device, no on/off word
    ],
)
def test_mute_volume_and_device_writes_are_output_state(
    storable: str, param: str, value: object
) -> None:
    assert is_output_state(storable, param, value), (storable, param)


@pytest.mark.parametrize(
    ("storable", "param", "value"),
    [
        ("geometry", "Breast Volume", 0.5),  # a MORPH: "volume" on a non-audio storable
        ("HeadAudioSource", "pitch", 1.2),  # sound, but not its level
        ("HeadAudioSource", "playClip", "moan1"),  # firing a clip is playback, not output state
        ("hipControl", "positionState", "On"),
        ("plugin#0_VAMMoan", "Intensity", 0.4),
        ("plugin#0_Commuter", "commute", True),  # review M5: "mute" as a WORD, not a substring
        ("plugin#0_Alchemy", "transmuted", True),
        # PM-3 review M-7: words that contain "volume" or a mute but are not sound.
        ("plugin#0_PostMagic", "Volumetric Fog", True),
        ("plugin#0_Naturalis", "Breast Volume", 0.5),
        ("plugin#0_X", "mutex", 1),
        ("plugin#0_X", "permuted", 1),
        ("plugin#0_Physics", "Gain", 1.0),  # gain counts only on an audio storable
        ("plugin#0_X", "Active", True),
    ],
)
def test_other_writes_are_not_output_state(storable: str, param: str, value: object) -> None:
    assert not is_output_state(storable, param, value), (storable, param)
