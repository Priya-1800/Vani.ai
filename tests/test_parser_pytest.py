"""Additional speaker/timestamp boundaries expressed as pytest cases."""
from copy import deepcopy

import pytest

from app.transcript_parser import parse_transcribe, TranscriptParseError
from test_transcript_parser import sample


@pytest.mark.parametrize("kind", ["duration", "length"])
def test_long_single_speaker_turns_are_split_into_readable_subtitles(kind):
    second_end = "12" if kind == "duration" else "2"
    first_text = "a" * 159 if kind == "length" else "First"
    document = {"results": {
        "speaker_labels": {"segments": [{
            "start_time": "0", "end_time": "20", "speaker_label": "spk_0", "items": []
        }]},
        "items": [
            {"type": "pronunciation", "start_time": "0", "end_time": "1",
             "alternatives": [{"content": first_text}]},
            {"type": "pronunciation", "start_time": "1.1", "end_time": second_end,
             "alternatives": [{"content": "Second"}]},
        ],
    }}
    result = parse_transcribe(document)
    assert len(result["segments"]) == 2
    assert [group["speaker"] for group in result["segments"]] == [1, 1]
    assert "\n\n2\n" in result["srt"]


def test_reordered_speaker_spans_do_not_reassign_words():
    document = deepcopy(sample())
    document["results"]["speaker_labels"]["segments"].reverse()
    assert parse_transcribe(document) == parse_transcribe(sample())


@pytest.mark.parametrize("label", ["spk_-1", "spk_10", "unknown", None])
def test_invalid_speaker_labels_never_become_invented_names(label):
    document = deepcopy(sample())
    document["results"]["speaker_labels"]["segments"][0]["speaker_label"] = label
    with pytest.raises(TranscriptParseError, match="Speaker labels"):
        parse_transcribe(document)


@pytest.mark.parametrize("location", ["word", "segment"])
def test_reversed_time_intervals_are_rejected(location):
    document = deepcopy(sample())
    item = (document["results"]["items"][0] if location == "word"
            else document["results"]["speaker_labels"]["segments"][0])
    item["start_time"], item["end_time"] = "4", "3"
    with pytest.raises(TranscriptParseError):
        parse_transcribe(document)


def test_tenth_speaker_is_numbered_ten():
    document = {"results": {"items": [{
        "type": "pronunciation", "start_time": "1", "end_time": "2",
        "speaker_label": "spk_9", "alternatives": [{"content": "Yes"}]
    }]}}
    result = parse_transcribe(document)
    assert result["segments"][0]["speaker"] == 10
    assert result["text"].startswith("Speaker 10 [")


def test_punctuation_without_speech_does_not_fabricate_a_speaker():
    result = parse_transcribe({"results": {"items": [
        {"type": "punctuation", "alternatives": [{"content": "."}]}
    ]}})
    assert result["segments"] == []
    assert result["text"] == result["srt"] == ""
