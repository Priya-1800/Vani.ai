"""Convert Amazon Transcribe speaker segments/items into safe TXT/SRT/JSON data."""
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
import re


class TranscriptParseError(ValueError):
    pass


def _time(value):
    try:
        result = Decimal(str(value))
        if not result.is_finite() or not Decimal(0) <= result <= Decimal(172800):
            raise ValueError
        return result
    except (InvalidOperation, ValueError, TypeError):
        raise TranscriptParseError("The transcription contains invalid timestamps.") from None


def _speaker(label):
    match = re.fullmatch(r"spk_([0-9])", str(label))
    if not match:
        raise TranscriptParseError("Speaker labels are missing or unsupported.")
    return int(match.group(1)) + 1


def timestamp(seconds, subtitle=False):
    value = _time(seconds)
    if subtitle:
        milliseconds = int((value * 1000).quantize(Decimal(1), rounding=ROUND_HALF_UP))
        hours, rest = divmod(milliseconds, 3_600_000)
        minutes, rest = divmod(rest, 60_000)
        secs, millis = divmod(rest, 1000)
        return f"{hours:02}:{minutes:02}:{secs:02},{millis:03}"
    whole = int(value)
    hours, rest = divmod(whole, 3600)
    minutes, secs = divmod(rest, 60)
    return f"{hours:02}:{minutes:02}:{secs:02}" if hours else f"{minutes:02}:{secs:02}"


def parse_transcribe(document):
    try:
        results = document["results"]
        items = results["items"]
        segments = results.get("speaker_labels", {}).get("segments", [])
        if not isinstance(items, list) or not isinstance(segments, list) or len(items) > 100_000:
            raise ValueError
        spans, word_labels = [], {}
        for index, segment in enumerate(segments):
            start, end = _time(segment["start_time"]), _time(segment["end_time"])
            label = segment["speaker_label"]
            _speaker(label)
            if end < start:
                raise ValueError
            spans.append((start, end, label, index))
            for word in segment.get("items", []):
                key = (_time(word["start_time"]), _time(word["end_time"]))
                word_labels[key] = (word.get("speaker_label", label), index)
        spans.sort(key=lambda span: (span[0], span[1]))
        groups, pointer = [], 0
        for item in items:
            alternatives = item.get("alternatives", [])
            text = re.sub(r"\s+", " ", str(alternatives[0].get("content", ""))).strip() if alternatives else ""
            if not text:
                continue
            if item.get("type") == "punctuation":
                if groups:
                    groups[-1]["text"] += text
                continue
            if item.get("type") != "pronunciation":
                continue
            start, end = _time(item["start_time"]), _time(item["end_time"])
            if end < start:
                raise ValueError
            matched = word_labels.get((start, end))
            if matched:
                label, span_id = matched
            else:
                while pointer < len(spans) and spans[pointer][1] < start:
                    pointer += 1
                if pointer < len(spans) and spans[pointer][0] <= start and end <= spans[pointer][1] + Decimal("0.01"):
                    _, _, label, span_id = spans[pointer]
                else:
                    label, span_id = item.get("speaker_label"), -1
            speaker = _speaker(label)
            previous = groups[-1] if groups else None
            # Break long turns into readable subtitle cues without changing speakers.
            new_line = (previous is None or previous["speaker"] != speaker or previous["_span"] != span_id
                        or start - Decimal(str(previous["end"])) > Decimal("1.5")
                        or end - Decimal(str(previous["start"])) > 10
                        or len(previous["text"]) + len(text) > 160)
            if new_line:
                groups.append({"speaker": speaker, "start": float(start), "end": float(end),
                               "text": text, "_span": span_id})
            else:
                previous["text"] += " " + text
                previous["end"] = max(previous["end"], float(end))
        for group in groups:
            del group["_span"]
        lines = [f"Speaker {g['speaker']} [{timestamp(g['start'])} - {timestamp(g['end'])}]: {g['text']}"
                 for g in groups]
        subtitles = []
        for index, group in enumerate(groups, 1):
            end = max(Decimal(str(group["end"])), Decimal(str(group["start"])) + Decimal("0.001"))
            subtitles.append(f"{index}\n{timestamp(group['start'], True)} --> {timestamp(end, True)}\n"
                             f"Speaker {group['speaker']}: {group['text']}\n")
        return {"text": "\n".join(lines), "segments": groups, "srt": "\n".join(subtitles),
                "language": results.get("language_code")}
    except TranscriptParseError:
        raise
    except (KeyError, ValueError, TypeError, AttributeError, IndexError):
        raise TranscriptParseError("The transcription result has an unsupported structure.") from None
