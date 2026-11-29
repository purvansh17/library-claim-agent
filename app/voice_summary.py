import json
import wave
from functools import lru_cache
from pathlib import Path

from .schemas import Packet

VOICE = Path(__file__).parent / "static" / "voice"
RATE = 16_000


@lru_cache(maxsize=1)
def word_clips() -> dict[str, bytes]:
    index = json.loads((VOICE / "summary-words.json").read_text(encoding="utf-8"))
    with wave.open(str(VOICE / "summary-words.wav"), "rb") as bank:
        if (bank.getnchannels(), bank.getsampwidth(), bank.getframerate()) != (1, 2, RATE):
            raise ValueError("Unexpected summary audio format")
        clips = {}
        for name, (start, length) in index.items():
            if start < 0 or length <= 0 or start + length > bank.getnframes():
                raise ValueError("Invalid summary word range")
            bank.setpos(start)
            clips[name] = bank.readframes(length)
    return clips


def number_words(count: int) -> list[str]:
    if count < 20:
        return [str(count)]
    for size, word in ((10**9, "billion"), (10**6, "million"), (1000, "thousand"), (100, "hundred")):
        if count >= size:
            amount, remainder = divmod(count, size)
            return number_words(amount) + [word] + (number_words(remainder) if remainder else [])
    tens, ones = divmod(count, 10)
    return [str(tens * 10)] + ([str(ones)] if ones else [])


def write_summary_audio(path: Path, packet: Packet) -> None:
    books = packet.totals.book_count
    titles = packet.totals.books_identified
    items = len(packet.items)
    phrases = [
        ["logged", *number_words(books), "book" if books == 1 else "books"],
        [*number_words(titles), "title" if titles == 1 else "titles", "identified"],
        [*number_words(items), "other_item" if items == 1 else "other_items"],
        ["ready"],
    ]
    clips = word_clips()
    word_gap = bytes(RATE * 2 * 25 // 1000)
    phrase_gap = bytes(RATE * 2 * 180 // 1000)
    audio = phrase_gap.join(word_gap.join(clips[word] for word in phrase) for phrase in phrases)
    temporary = path.with_suffix(".tmp")
    with wave.open(str(temporary), "wb") as summary:
        summary.setparams((1, 2, RATE, 0, "NONE", "not compressed"))
        summary.writeframes(audio)
    temporary.replace(path)
