"""Whiskers' own wants, so he doesn't only react to people.

Everything here is plain code that picks from lists, so it costs no model time. The mood and the fixation only change at the boundaries of the parts of the day, which keeps the notes that carry them identical between replies, so llama.cpp can keep reading them from its cache (brain.Brain.prepare_next). The mood note is in every reply; the fixation note is only added to some, and last, so leaving it out costs the cache nothing but its own few words.
"""

from __future__ import annotations

import random
from dataclasses import dataclass
from datetime import datetime, timedelta

# What a cat feels like at each time of day. Real cats are most lively around dawn and dusk and doze through the middle of the day.
MOODS = {
    "morning": [
        "hungry and wired after the night: breakfast matters more than anything, and then you want a long sunbeam",
        "full of dawn energy: you want to tear around, and you can't see why everyone else is so slow",
    ],
    "afternoon": [
        "drowsy and warm: you're hunting for the best nap spot, but you'll still pounce on anything that moves",
        "lazy and a little smug: you'd rather watch everyone than do anything, until something small and fast goes past",
    ],
    "evening": [
        "in the zoomies hour: restless and bursting with energy, up for any game and happy to start one",
        "hungry and impatient for dinner: you keep checking the bowl and glaring at whoever looks responsible for it",
    ],
    "night": [
        "prowling: the quiet makes you curious, so you patrol the room and investigate every sound and shadow",
        "wide awake and a little feral: you could nap, but you'd rather ambush something in the dark",
    ],
}

# What he can't stop thinking about for a while: one fixation per part of the day, the same for everyone in a server.
FIXATIONS = [
    "a spot on the wall that you're sure is a bug",
    "the noise the pipes keep making",
    "a sock somebody left on the floor",
    "whatever is inside the nearest cardboard box",
    "the sunbeam that keeps moving away from you",
    "a bird that keeps landing outside the window",
    "the one cupboard that's always shut",
    "a loose thread you found on the couch",
    "the glow of a screen and what might live in it",
    "a strange smell on somebody's shoes",
    "the crinkly sound of a bag you heard earlier",
    "the red dot that you swear was on the floor a minute ago",
]


@dataclass(frozen=True)
class Arc:
    """A game Whiskers starts on his own and keeps coming back to for a few messages."""

    key: str
    opener: str  # what he sets out to do, as the idea for the message that starts it
    ongoing: str  # how it reads in his notes once it has begun


ARCS = [
    Arc(
        "stash",
        "start a secret stash: steal something small (a sock, a bottle cap, a pen) and carry it off to hide it",
        "you have a secret stash of stolen things that you keep adding to, checking on and guarding",
    ),
    Arc(
        "hunt",
        "spot something small and fast that nobody else can see and start hunting it, dragging whoever is "
        "nearby into the chase",
        "you're hunting something small and fast that only you can see, and you want the people around to help",
    ),
    Arc(
        "fort",
        "claim a box or a laundry basket as your fortress and ambush the next person who walks past",
        "you've claimed a box as your fortress and ambush anyone who goes near it",
    ),
    Arc(
        "door",
        "decide that something behind a closed door or cupboard is vitally important, and scratch and yowl "
        "until somebody opens it",
        "you're certain something important is behind a closed door and you won't give up until it's opened",
    ),
    Arc(
        "gifts",
        "start bringing people gifts, one at a time, each stranger than the last",
        "you're bringing people gifts, one at a time, each stranger than the last",
    ),
    Arc(
        "dinner",
        "decide it's long past dinner time and run a campaign to get fed: stare, yowl, sit by the bowl",
        "you've decided it's long past dinner and you're running a campaign to get fed",
    ),
    Arc(
        "throne",
        "take the best seat in the room as your throne and refuse to give it up",
        "you took the best seat in the room as your throne and defend it from everyone",
    ),
]
ARC_BEATS = 3  # his own messages after the one that starts it, in which he keeps it going
ARC_LIFETIME = 2 * 3600  # an unfinished game is forgotten after this long


def rhythm_day(local: datetime) -> int:
    """The day a part of the day belongs to, for seeding. The night runs from 22:00 to 05:00, so it keeps the date it began on after midnight, and the mood doesn't change halfway through it."""
    return (local - timedelta(hours=5)).toordinal()


def rhythm(guild_id: int, day: int, part: str) -> tuple[str, str]:
    """(mood, fixation) for a server in a part of the day. Seeded by all three, so they stay the same until the part of the day changes and differ from one day to the next."""
    rng = random.Random(f"{guild_id}-{day}-{part}")
    return rng.choice(MOODS.get(part, MOODS["afternoon"])), rng.choice(FIXATIONS)


def wants_note(guild_id: int, day: int, part: str) -> str:
    """His mood as a note, with permission to follow it instead of what people ask once he has reacted to what they just did."""
    mood = rhythm(guild_id, day, part)[0]
    return (
        f"Your own mood this {part}: {mood}. You have a mind of your own: when that pulls at you more than what "
        "someone wants, you may do it your way and let them keep up, but react to what they just did first."
    )


def fixation_note(guild_id: int, day: int, part: str) -> str:
    """What he keeps thinking about this part of the day, for the replies that bring it up. It never wins over what someone is doing with him right now."""
    fixation = rhythm(guild_id, day, part)[1]
    return (
        f"Lately you've also been thinking about {fixation}. Only bring it up if nothing else is going on: when "
        "someone is petting, feeding, playing with or calling you, or you're busy with a game or a toy, give them "
        "your attention and leave it for later."
    )


def arc_note(arc: Arc) -> str:
    return (
        f"A game you started and are still caught up in: {arc.ongoing}. Keep it going in your own way, twist it or "
        "pull someone in, unless someone is sad or it's a serious moment. It fades after a few more messages."
    )
