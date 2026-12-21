"""Speaker/timestamp parsing tests; no model or AWS calls."""
import unittest
from app.transcript_parser import parse_transcribe, timestamp, TranscriptParseError


def sample():
    return {"results": {
        "language_code": "en-IN",
        "speaker_labels": {"segments": [
            {"start_time": "0.00", "end_time": "1.00", "speaker_label": "spk_0", "items": [
                {"start_time": "0.10", "end_time": "0.4", "speaker_label": "spk_0"},
                {"start_time": "0.5", "end_time": "0.8", "speaker_label": "spk_0"}]},
            {"start_time": "1.2", "end_time": "2.0", "speaker_label": "spk_1", "items": [
                {"start_time": "1.2", "end_time": "1.8", "speaker_label": "spk_1"}]},
        ]},
        "items": [
            {"type": "pronunciation", "start_time": "0.1", "end_time": "0.40", "alternatives": [{"content": "Hello"}]},
            {"type": "punctuation", "alternatives": [{"content": ","}]},
            {"type": "pronunciation", "start_time": "0.5", "end_time": "0.8", "alternatives": [{"content": "Priya"}]},
            {"type": "punctuation", "alternatives": [{"content": "."}]},
            {"type": "pronunciation", "start_time": "1.2", "end_time": "1.8", "alternatives": [{"content": "नमस्कार"}]},
            {"type": "punctuation", "alternatives": [{"content": "।"}]},
        ],
    }}


class ParserTests(unittest.TestCase):
    def test_speakers_start_at_one_and_punctuation_stays_with_previous_word(self):
        result = parse_transcribe(sample())
        self.assertEqual([line["speaker"] for line in result["segments"]], [1, 2])
        self.assertEqual(result["segments"][0]["text"], "Hello, Priya.")
        self.assertEqual(result["segments"][1]["text"], "नमस्कार।")
        self.assertEqual(result["text"], "Speaker 1 [00:00 - 00:00]: Hello, Priya.\nSpeaker 2 [00:01 - 00:01]: नमस्कार।")

    def test_srt_has_milliseconds_and_sequential_cues(self):
        result = parse_transcribe(sample())
        self.assertEqual(result["srt"], "1\n00:00:00,100 --> 00:00:00,800\nSpeaker 1: Hello, Priya.\n\n"
                         "2\n00:00:01,200 --> 00:00:01,800\nSpeaker 2: नमस्कार।\n")
        self.assertEqual(result["language"], "en-IN")

    def test_segment_ranges_are_used_when_nested_items_are_absent(self):
        document = sample()
        for segment in document["results"]["speaker_labels"]["segments"]:
            segment.pop("items")
        self.assertEqual([g["speaker"] for g in parse_transcribe(document)["segments"]], [1, 2])

    def test_speaker_number_is_stable_after_returning_to_a_previous_speaker(self):
        document = sample()
        document["results"]["speaker_labels"]["segments"].append(
            {"start_time": "3", "end_time": "4", "speaker_label": "spk_0", "items": []})
        document["results"]["items"].append(
            {"type": "pronunciation", "start_time": "3", "end_time": "4", "alternatives": [{"content": "Again"}]})
        self.assertEqual([g["speaker"] for g in parse_transcribe(document)["segments"]], [1, 2, 1])

    def test_silence_produces_empty_download_content(self):
        self.assertEqual(parse_transcribe({"results": {"items": []}}),
                         {"text": "", "segments": [], "srt": "", "language": None})

    def test_unlabelled_speech_is_not_falsely_assigned_to_a_person(self):
        document = sample()
        document["results"].pop("speaker_labels")
        with self.assertRaises(TranscriptParseError):
            parse_transcribe(document)

    def test_invalid_structures_and_timestamps_are_rejected(self):
        for document in ({}, None, {"results": {"items": {}}}):
            with self.assertRaises(TranscriptParseError):
                parse_transcribe(document)
        for value in ("NaN", "Infinity", "-1", None):
            with self.assertRaises(TranscriptParseError):
                timestamp(value)

    def test_srt_rounding_carries_into_the_next_minute_and_hours_work(self):
        self.assertEqual(timestamp("59.9996", True), "00:01:00,000")
        self.assertEqual(timestamp(3601), "01:00:01")

    def test_zero_duration_word_gets_a_positive_subtitle_duration(self):
        document = {"results": {"items": [{"type": "pronunciation", "start_time": "1", "end_time": "1",
                                          "speaker_label": "spk_0", "alternatives": [{"content": "Yes"}]}]}}
        self.assertIn("00:00:01,000 --> 00:00:01,001", parse_transcribe(document)["srt"])

    def test_words_cannot_inject_extra_subtitle_cues(self):
        document = sample()
        document["results"]["items"][0]["alternatives"][0]["content"] = "Hello\n\n100"
        self.assertEqual(parse_transcribe(document)["segments"][0]["text"], "Hello 100, Priya.")
