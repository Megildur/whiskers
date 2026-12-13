"""Small text helpers: tidying Discord messages for the model and the model's output for Discord."""

from __future__ import annotations

import json
import re
from typing import NamedTuple
from urllib.parse import urlparse

CUSTOM_EMOJI = re.compile(r"<a?:(\w+):\d+>")
DISCORD_TIME = re.compile(r"<t:\d+(?::\w)?>")
URL = re.compile(r"https?://[^\s<>]+")
IMAGE_FILE = re.compile(r"\.(png|jpe?g|webp|bmp)$", re.I)
VIDEO_FILE = re.compile(r"\.(mp4|mov|webm)$", re.I)
WORD = re.compile(r"[a-z0-9']{3,}")
SPEAKER_LABEL = re.compile(r"^\**\s*([^\s:*][^:\n*]{0,40}?)\s*(?:\*\*)?\s*:\s*(?:\*\*)?\s*")

# Sounds a cat can make, stretched any amount and run together: meeeow, mreow, mrrrp, prrt, hsss, mrrpmrrp...
CAT_SOUND = re.compile(
    r"^(?:m+r*e+o+w+|m+r*e+w+|m+i*a+o+w*|m+r+(?:r|p|a+p|o+w+)+|m+r*e{2,}p+|p+u*r{2,}[prt]*|p+r+[pt]+|h+i*s{2,}|"
    r"c+h+i*r+u*p+|t+r+i*l+|n+y+a+n*|y+e*o+w+l*|r+a+w+r+|b+r{2,}[pt]*|g+r{2,}|r{2,}[pt]*|m{2,}|m+l+e+m+|"
    r"b+l+e+p+|n+o+m+)+$",
    re.I,
)
# Words for the sounds a cat makes, inside actions: *purrs*, *starts purring*, *lands with a yowl*.
SOUND_WORD = re.compile(r"\b(?:purr|me+o+w|mew|hiss|chirp|chirrup|trill|yowl|growl|mrr|mreow)\w*", re.I)
ACTION_OR_PLAIN = re.compile(r"(\*[^*\n]+\*|(?<!\w)_[^_\n]+_(?!\w))")
SPEECH_IN_ACTION = re.compile(
    r"[\"“”:]|\b(says?|said|whispers?|speaks?|talks?|telepath\w*)\b|\b(thinks?|thoughts?)\s+(that|you|i|he|she|they)\b",
    re.I,
)
# Plain text right after an action that carries the action on: "*launches up*, lands running and hides"
NARRATION = re.compile(r"^(?:[,;]|(?:and|then|before|while|until|as)\b)", re.I)
NOT_NARRATION = re.compile(r"[\"“”?]|\b(i|i'm|me|my|you|you're|your|we|hi|hello|hey)\b", re.I)
# Where an action's speech can be cut off: "..., then back to the box, as if to say 'mine!'"
CLAUSE_BREAK = re.compile(r"[,;]|\s(?:as if|as though|like|and)\b", re.I)
WAG = re.compile(r"\b([Ww])ag(s|ging|ged)?\b")

STOPWORDS = frozenset(
    """
the and you your you're for are was were but not with this that have has had what when where who why how
just like can could would should will its it's about from they them their there then than into out our
very really too also some any all get got going gonna want did does doing don't i'm im lol lmao yes yeah
okay one two now here him her his she he we me my mine yours been being because which while over more
much most own same such only other again still ever even well back make made know think see say said
""".split()
)


def describe_link(url: str) -> str:
    """A link as what people see in Discord: "[sends a gif: cat vibing]" instead of a long URL."""
    parsed = urlparse(url)
    host = parsed.netloc.lower().removeprefix("www.").removeprefix("m.")
    path = parsed.path.rstrip("/")
    slug = path.rsplit("/", 1)[-1]
    if host.endswith("imgflip.com") and "/gif/" in path:
        return "[sends a gif]"
    if host.endswith("tenor.com") or host.endswith("giphy.com") or slug.lower().endswith(".gif"):
        if "/view/" in path:  # tenor.com/view/cat-vibing-gif-18913937
            words = re.sub(r"-gif-\d+$", "", slug)
        elif "/gifs/" in path and "-" in slug:  # giphy.com/gifs/cat-funny-3o7TKSjRrfIPjeiVyM
            words = slug.rsplit("-", 1)[0]
        else:
            words = ""
        words = " ".join(words.replace("-", " ").split())
        return f"[sends a gif: {words}]" if words else "[sends a gif]"
    if host.endswith("discordapp.com") or host.endswith("discordapp.net"):
        if IMAGE_FILE.search(path):
            return "[sends a picture]"
        if VIDEO_FILE.search(path):
            return "[sends a video]"
    if host in ("youtube.com", "youtu.be", "music.youtube.com"):
        return "[shares a YouTube video]"
    if host.endswith("tiktok.com"):
        return "[shares a TikTok]"
    if host in ("twitter.com", "x.com", "fxtwitter.com", "vxtwitter.com"):
        return "[shares a tweet]"
    if host.endswith("twitch.tv"):
        return "[shares a Twitch stream]"
    if host.endswith("spotify.com"):
        return "[shares a song]"
    return f"[shares a link: {host}]" if host else "[shares a link]"


def readable(content: str) -> str:
    """Discord markup the model doesn't need to see, made plain."""
    content = CUSTOM_EMOJI.sub(r":\1:", content)
    content = DISCORD_TIME.sub("[a time]", content)
    content = URL.sub(lambda m: describe_link(m.group(0)), content)
    lines = (" ".join(line.split()) for line in content.splitlines())
    return "\n".join(line for line in lines if line)


def person_name(display_name: str, fallback: str = "someone") -> str:
    """A Discord display name as a plain name, so the model treats it as a person, not a thing.

    "ANGEL ‼️" -> "Angel", "xX_Shadow_Xx" stays, emoji and decorations go.
    """
    kept = "".join(ch if ch.isalnum() or ch in " '-_." else " " for ch in display_name)
    name = " ".join(kept.split()).strip(" -_.'")
    if not name:
        name = " ".join("".join(ch if ch.isalnum() else " " for ch in fallback).split()) or "someone"
    if name.isupper() and len(name) > 3:
        name = name.title()
    return name[:32]


def keywords(text: str, limit: int = 8) -> list[str]:
    seen: list[str] = []
    for word in WORD.findall(text.lower()):
        word = word.strip("'")
        if len(word) >= 3 and word not in STOPWORDS and word not in seen:
            seen.append(word)
    return seen[:limit]


def clean_reply(text: str, bot_name: str, other_names: list[str]) -> str:
    """Turn raw model output into one Discord message from the cat."""
    others = {name.lower() for name in other_names if name}
    bot = bot_name.lower()
    lines: list[str] = []
    for line in text.strip().splitlines():
        stripped = line.strip()
        if stripped.startswith("(") and "private notes" in stripped.lower():
            break
        label = SPEAKER_LABEL.match(stripped)
        if label:
            speaker = label.group(1).strip().lower()
            if speaker == bot:
                line = stripped[label.end() :]
            elif speaker in others:
                break  # the model started writing someone else's next message
        lines.append(line)
    text = "\n".join(lines).strip()
    if len(text) >= 2 and text[0] == text[-1] == '"' and text.count('"') == 2:
        text = text[1:-1].strip()
    text = text.replace("@everyone", "@\u200beveryone").replace("@here", "@\u200bhere")
    text = re.sub(r"\n{3,}", "\n\n", text)
    if len(text) > 1900:
        cut = text[:1900]
        end = max(cut.rfind(". "), cut.rfind("* "), cut.rfind("\n"))
        text = cut[: end + 1] if end > 1000 else cut
    return text.strip()


def split_message(text: str, limit: int = 2000) -> list[str]:
    chunks: list[str] = []
    while len(text) > limit:
        cut = text.rfind("\n", 0, limit)
        if cut < limit // 2:
            cut = text.rfind(" ", 0, limit)
        if cut < limit // 2:
            cut = limit
        chunks.append(text[:cut].rstrip())
        text = text[cut:].lstrip()
    if text:
        chunks.append(text)
    return chunks


def ago(seconds: float) -> str:
    minutes = seconds / 60
    if minutes < 2:
        return "just now"
    for size, unit in ((60 * 24 * 30, "month"), (60 * 24 * 7, "week"), (60 * 24, "day"), (60, "hour"), (1, "minute")):
        if minutes >= size:
            count = int(minutes // size)
            return f"{count} {unit}{'s' if count != 1 else ''} ago"
    return "just now"


def is_cat_sound(token: str) -> bool:
    letters = re.sub(r"[^A-Za-z-]", "", token)
    if not letters.strip("-"):
        return False  # punctuation or emoji on their own; small models scatter emoji everywhere
    return all(CAT_SOUND.match(part) for part in letters.split("-") if part)


def _calm(action: str) -> str:
    """*GLARES UP AT THE WINDOW* -> *glares up at the window*. Short shouts like *YOWLS* stay."""
    letters = [ch for ch in action if ch.isalpha()]
    if len(letters) >= 12 and sum(ch.isupper() for ch in letters) > len(letters) * 0.6:
        return action.lower()
    return action


def _before_speech(action: str) -> str:
    """An action up to any speech in it: *looks up, then back at the box, as if to say 'mine!'* keeps
    *looks up, then back at the box*. "" if the speech starts the action."""
    match = SPEECH_IN_ACTION.search(action)
    if not match:
        return action
    head = action[: match.start()]
    cut = max((m.start() for m in CLAUSE_BREAK.finditer(head)), default=0)
    return head[:cut].strip(" ,;")


def cat_only(text: str) -> str:
    """Keep only what a cat that can't talk could do: *actions* and cat sounds.

    Small models drift into human words even when told not to, so this is enforced here instead of
    trusting the prompt. Returns "" if nothing cat-like is left.
    """
    text = re.sub(r"\*{2,}", "", text)  # bold markers; single asterisks are actions
    text = re.sub(r"[{}]", " ", text)  # stray JSON braces
    text = re.sub(r"(?<=\w) \* (?=\w)", ", ", text)  # *yowls * crash-lands* : asterisks used as commas
    if text.count("*") % 2:  # "*MRRP! *dashes over*": a sound took the action's opening asterisk
        text = re.sub(
            r"\*\s*([^*\s][^*]*?)\s+\*(?=\S)",
            lambda m: m.group(1) + " *" if all(is_cat_sound(t) for t in m.group(1).split()) else m.group(0),
            text,
            count=1,
        )
    if text.count("*") % 2 and re.search(r"\*\s*\w[^*]*$", text):
        text += "*"  # an action that was never closed
    kept: list[str] = []
    for part in ACTION_OR_PLAIN.split(text):
        part = part.strip()
        if not part:
            continue
        if part[0] in "*_" and part[-1] == part[0] and len(part) > 2:
            action = _before_speech(" ".join(part[1:-1].split()).strip(" ,;"))
            if action:
                kept.append(f"*{_calm(action)}*")
            continue
        words = part.split()
        trailing: list[str] = []
        while words and is_cat_sound(words[-1]):
            trailing.insert(0, words.pop())
        rest = " ".join(words)
        narration = rest.strip(" ,;.")
        if (
            narration
            and kept
            and kept[-1].startswith("*")
            and NARRATION.match(rest)
            and not NOT_NARRATION.search(rest)
            and not SPEECH_IN_ACTION.search(rest)
        ):
            # The model forgot the asterisks partway through an action; keep it as part of that action.
            joiner = ", " if rest[0] in ",;" else " "
            kept[-1] = kept[-1][:-1] + joiner + _calm(narration) + "*"
            words = []
        sounds = [token.strip("*_") for token in words + trailing if is_cat_sound(token)]
        if sounds:
            kept.append(" ".join(sounds))
    result = " ".join(kept)
    if len(result) > 400:
        result = result[:400].rsplit("*", 1)[0].rstrip()
        if result.count("*") % 2:
            result += "*"
    return result


def says_sound(reply: str) -> bool:
    """True if Whiskers says a cat sound out loud (MRRP!), not just does one inside an action (*purrs*)."""
    return any(
        is_cat_sound(token)
        for part in ACTION_OR_PLAIN.split(reply)
        if not part.strip().startswith(("*", "_"))
        for token in part.split()
    )


def spoken_sounds(reply: str) -> list[str]:
    """The cat sounds Whiskers says out loud in a reply, as written: "*pounces* MRRP!" gives ["MRRP"], and "MRRP!MRRP" or "mrrp-mrrp" give two."""
    return [
        token
        for part in ACTION_OR_PLAIN.split(reply)
        if not part.strip().startswith(("*", "_"))
        for token in re.findall(r"[A-Za-z]+", part)
        if is_cat_sound(token)
    ]


def same_sound(messages: list[str], times: int = 3) -> str:
    """The sound Whiskers has said out loud in each of his last `times` messages, or "". Spellings that differ only in repeated letters count as one sound (MRRP, Mrrrp), and it's given as he last wrote it, in capitals; different sounds stay apart (purr, prr). Within one moment the same sound is fine; three replies in a row is the model falling into a habit (MRRP was 30 of 39 sounds over a week of real chat)."""
    if len(messages) < times:
        return ""

    def key(sound: str) -> str:
        return re.sub(r"(.)\1+", r"\1", sound.lower())

    shared: set[str] | None = None
    for message in messages[-times:]:
        keys = {key(s) for s in spoken_sounds(message)}
        shared = keys if shared is None else shared & keys
        if not shared:
            return ""
    last = [s for s in spoken_sounds(messages[-1]) if key(s) in shared]
    return last[-1].upper() if last else ""


# A reply that opens by just reacting (tilting his head, looking, pausing) instead of doing something.
PASSIVE_START = re.compile(
    r"^[^a-z]*(tilts|tips|cocks|looks|stares|blinks|watches|freezes|stops|pauses|peers|"
    r"glances)\b",
    re.I,
)

# Where Whiskers is, from his own note after a reply ("in Kenobi's arms, purring", "on the floor by the desk"),
# so the next reply only does what he can do from there.
HELD = re.compile(
    r"\b(in (\w+'s |his |her |their |both )?(arms|hands)|held|being carried|carried|cradled|hugged)\b", re.I
)
ON_PERSON = re.compile(r"\b(lap|belly|chest|shoulder|stomach)\b", re.I)
UP_HIGH = re.compile(
    r"\b(on|onto|across) (the |a |an |his |her |their |\w+'s )?(kitchen |coffee |dining )?(table|desk|counter|"
    r"countertop|shelf|bookshelf|windowsill|window sill|ledge|fridge|dresser|cabinet|keyboard|laptop|"
    r"armrest|chair arm|arm of|back of the|cat tree|top of)\b",
    re.I,
)
ON_FURNITURE = re.compile(
    r"\b(on|in) (the |a |his |her |their |\w+'s )?(couch|sofa|bed|chair|cushion|pillow|ottoman|"
    r"stool|beanbag)\b",
    re.I,
)
ON_FLOOR = re.compile(r"\b(floor|ground|rug|carpet)\b|\bunder (the |a )?(couch|bed|table|desk|chair)\b", re.I)
TOY = re.compile(r"\b(toys?|mouse|ball|feather|wand|string|yarn|catnip|bell|sock|bottle cap|hair tie)\b", re.I)
REACH = {
    "held": "You're being held, so you can't walk, sit, jump or reach anything, and your paws aren't free: you can "
    "purr, go limp, knead their arm, rub your head on their chest or chin, or squirm to get down.",
    "person": "You're on someone: you can reach them, but to go anywhere else you hop down first.",
    "high": "You're up high: you can reach what's up there; to get down to the floor or onto a lap, jump down first.",
    "furniture": "You're on furniture: you can reach whoever is on it with you; for the floor, a table or anyone "
    "else, hop down or jump across first.",
    "floor": "You're on the floor: you can reach legs, feet and things on the floor, but nothing on a table, desk, "
    "counter or anyone's lap until you jump up.",
}


def position_of(now: str) -> str | None:
    """Where Whiskers is, roughly, from his note: held, on a person, up high, on furniture or on the floor."""
    for name, pattern in (
        ("held", HELD),
        ("person", ON_PERSON),
        ("high", UP_HIGH),
        ("furniture", ON_FURNITURE),
        ("floor", ON_FLOOR),
    ):
        if pattern.search(now or ""):
            return name
    return None


MOVED = re.compile(
    r"\b(picks?|scoops?|lifts?|carries|carry|holds?|sets?|puts?|places?|drops?|tosses|hands?)\b"
    r".{0,30}\b(you|him|her|whiskers|kitty|the cat)\b",
    re.I,
)
REACHES_UP = re.compile(
    r"\b(on the (table|desk|counter)|keyboard|laptop|cup|mug|glass|plate|cereal|countertop)\b", re.I
)
GETS_UP = re.compile(
    r"\b(jump|jumps|jumped|hop|hops|hopped|leap|leaps|leapt|springs?|climbs?|scrambles?|vaults?|"
    r"stretches up|front paws on|paws on the edge)\b",
    re.I,
)
GETS_DOWN = re.compile(
    r"\b(wriggl|squirm|twists free|(leap|jump|hop|slide|slip|pour|spring|drop|tumble)s? (down|off|"
    r"out|free)|put down|set down)",
    re.I,
)
WALKS = re.compile(
    r"\b(pads|trots|walks|wanders|saunters|darts|runs|races|heads|sits down|stalks|creeps|prances|"
    r"strolls|scampers)\b",
    re.I,
)


def out_of_place(before: str, said: str, reply: str) -> str | None:
    """What doesn't fit about a reply, given where Whiskers was before it (`before`, his note) and what the
    person did (`said`): walking off while held, padding away from a lap without getting down, or reaching
    a table from the floor. None if it fits, or if the person just moved him."""
    if MOVED.search(said):
        return None
    where = position_of(before)
    if where == "held" and WALKS.search(reply) and not GETS_DOWN.search(reply):
        return "walks while being held"
    if where == "person" and WALKS.search(reply) and not GETS_DOWN.search(reply):
        return "walks off someone without getting down"
    if where == "floor" and REACHES_UP.search(reply) and not GETS_UP.search(reply):
        return "reaches up from the floor"
    return None


def makes_sound(text: str) -> bool:
    """True if a message has a cat sound in it, said ("MRRP!") or done (*purrs*, *hisses at the vacuum*)."""
    return bool(SOUND_WORD.search(text)) or any(is_cat_sound(token) for token in text.split())


def no_wagging(text: str) -> str:
    """*wags his tail* -> *swishes his tail*: cats don't wag their tails, but the model sometimes forgets."""
    endings = {None: "", "s": "es", "ging": "ing", "ged": "ed"}

    def fix(match: re.Match) -> str:
        return WAG.sub(lambda m: ("S" if m.group(1) == "W" else "s") + "wish" + endings[m.group(2)], match.group(0))

    return re.sub(r"\*[^*\n]+\*", fix, text)


def as_stage_directions(text: str, his: str = "its", himself: str = "itself") -> str:
    """Inside *actions*, "my"/"myself" become third person: *flops onto my back* -> *flops onto his back*."""

    def fix(match: re.Match) -> str:
        action = re.sub(r"\bmyself\b", himself, match.group(0))
        return re.sub(r"\b[Mm]y\b", his, action)

    return re.sub(r"\*[^*\n]+\*", fix, text)


def _json_string_field(text: str, field: str) -> str | None:
    """Pull one string field out of JSON that may be cut off before its end."""
    match = re.search(rf'"{field}"\s*:\s*"((?:[^"\\]|\\.)*)("?)', text)
    if not match:
        return None
    raw = match.group(1)
    try:
        return json.loads(f'"{raw}"')
    except ValueError:
        return raw.replace('\\"', '"').replace("\\n", "\n")


def parse_feeling(text: str) -> tuple[str, str]:
    """The "feeling" and "about" fields of a reply, lowercased and tidied; ("", "") if they're missing."""
    stripped = text.strip()
    try:
        data = json.loads(stripped)
    except ValueError:
        data = None
    if isinstance(data, dict):
        feeling, about = str(data.get("feeling") or ""), str(data.get("about") or "")
    else:
        feeling, about = _json_string_field(stripped, "feeling") or "", _json_string_field(stripped, "about") or ""
    return _tidy_feeling(feeling, about)


def parse_reply(text: str) -> tuple[str, str]:
    """Split a {"scene": ..., "reply": ...} answer. Falls back to treating the whole text as the reply."""
    stripped = text.strip()
    if not stripped.startswith("{"):
        return "", stripped
    try:
        data = json.loads(stripped)
        if isinstance(data, dict):
            return str(data.get("scene") or "").strip(), str(data.get("reply") or "").strip()
    except ValueError:
        pass
    return (_json_string_field(stripped, "scene") or "").strip(), (_json_string_field(stripped, "reply") or "").strip()


# In a JSON reply, the message is finished at the closing quote of "reply" (the grammar allows nothing else).
JSON_REPLY_FINISHED = re.compile(r'"reply"\s*:\s*"(?:[^"\\]|\\.)*"')


class ReplyParts(NamedTuple):
    scene: str
    reply: str
    feeling: str
    about: str
    now: str = ""  # where Whiskers is and what he's busy with after the message


def _tidy_feeling(feeling: str, about: str) -> tuple[str, str]:
    return feeling.strip().lower(), " ".join(about.split()).strip(" .\"'")[:60]


def read_reply(text: str) -> ReplyParts:
    """The parts of a JSON reply, even one cut off partway. Plain text is all message."""
    scene, reply = parse_reply(text)
    stripped = text.strip()
    now = ""
    if stripped.startswith("{"):
        try:
            data = json.loads(stripped)
            now = str(data.get("now") or "") if isinstance(data, dict) else ""
        except ValueError:
            now = _json_string_field(stripped, "now") or ""
    return ReplyParts(scene, reply, *parse_feeling(text), " ".join(now.split()).strip(" .")[:80])


def written_reply(text: str) -> str | None:
    """The message of a JSON reply that is still being written, once the model has finished writing it."""
    return parse_reply(text)[1] if JSON_REPLY_FINISHED.search(text) else None


def narration_as_action(text: str, name: str) -> str:
    """ "Whiskers leans into the hand and purrs." -> "*leans into the hand and purrs*": an action the model
    wrote without asterisks, which cat_only would otherwise drop. "" if it looks like speech."""
    line = " ".join(text.split())
    if not line or "*" in line or NOT_NARRATION.search(line) or SPEECH_IN_ACTION.search(line):
        return ""
    line = re.sub(rf"^(?:{re.escape(name)}|he|she|the cat)\s+", "", line, flags=re.I).rstrip(" .!")
    return f"*{line}*" if line[:1].islower() else ""


ACTION_FILLER = STOPWORDS | frozenset(
    """
softly gently slowly quickly then their them against into onto with from over away again while before after
around toward towards each other still just little bit eyes head tail paws paw hand hands legs leg lap ears ear
nose face fur body chest side
""".split()
)


def _stem(word: str) -> str:
    word = re.sub(r"(.)\1+", r"\1", word)  # purrrr -> pur, nuzzles -> nuzles
    for suffix in ("ing", "es", "ed", "s"):
        if word.endswith(suffix) and len(word) - len(suffix) >= 3:
            return word[: -len(suffix)]
    return word


# The word that starts each action in one of Whiskers' messages: at the start, after an asterisk, a comma or a full stop, or after "then", "and" and the like ("and then"), past an adverb ("then slowly pads").
ACTION_VERB = re.compile(
    r"(?:^|[,;.*]|\b(?:then|and|before|while|until|or)\b)(?:\s*\b(?:then|and)\b)*\s*(?:[a-z]+ly\s+)?"
    r"([a-z]{4,})",
    re.I,
)


def repeated_actions(messages: list[str], ignore: set[str] = frozenset(), limit: int = 4, times: int = 2) -> list[str]:
    """Things Whiskers keeps doing, in at least `times` of its recent messages, like "nuzzles" and "tilts".

    Only the verb that starts each action counts ("*looks up, then pounces*"), never the toy, place or person it's about, which a scene rightly keeps coming back to: told he was repeating "wand", he dropped the wand he was playing with. Sounds don't count either: a happy cat purrs again, and that's fine."""
    counts: dict[str, int] = {}
    shown: dict[str, str] = {}
    ignored = {word for name in ignore for word in re.findall(r"[a-z]+", name.lower())}  # "General Kenobi" is two words
    for message in messages:
        seen = set()
        for match in ACTION_VERB.finditer(message):
            word = match.group(1).lower()
            if not word.endswith("s") or word.endswith("ss"):
                continue  # his actions are written "looks", "pounces"; anything else is the thing he does it to
            if word in ACTION_FILLER or word in ignored or is_cat_sound(word) or SOUND_WORD.match(word):
                continue
            stem = _stem(word)
            if stem in seen:
                continue
            seen.add(stem)
            counts[stem] = counts.get(stem, 0) + 1
            shown.setdefault(stem, word)
    repeated = sorted((stem for stem, n in counts.items() if n >= times), key=lambda s: -counts[s])
    return [shown[stem] for stem in repeated[:limit]]
