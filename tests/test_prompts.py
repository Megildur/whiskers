from whiskers.db import StoredMessage
from whiskers.prompts import chat_turns, parse_journal, reflection_messages, reply_messages, reply_system_prompt


def msg(i, name, content, is_self=False):
    return StoredMessage(i, 1, 10, 100 + i, 0 if is_self else i, name, is_self, content, 1000.0 + i)


def test_turns_alternate_and_group_people():
    rows = [
        msg(1, "Whiskers", "*yawns*", is_self=True),
        msg(2, "Alice", "hi whiskers"),
        msg(3, "Bob", "he's asleep"),
        msg(4, "Whiskers", "*opens one eye*", is_self=True),
        msg(5, "Alice", "treat?"),
    ]
    turns = chat_turns(rows)
    assert [t["role"] for t in turns] == ["user", "assistant", "user"]
    assert turns[0]["content"] == "Alice: hi whiskers\nBob: he's asleep"


def test_turns_always_end_with_a_user_turn():
    turns = chat_turns([msg(1, "Alice", "hi"), msg(2, "Whiskers", "*meow*", is_self=True)])
    assert turns[-1]["role"] == "user"


def test_notes_come_before_the_newest_messages_so_they_can_be_read_ahead():
    from whiskers.prompts import prefill_messages

    rows = [msg(1, "Alice", "hi"), msg(2, "Whiskers", "*purrs*", is_self=True)]
    ahead = prefill_messages("SYSTEM", rows, ["It's night."], "Whiskers")
    assert [m["role"] for m in ahead] == ["system", "user", "assistant", "user"]
    assert ahead[-1]["content"] == "(Whiskers's private notes, not part of the chat)\n- It's night."

    later = reply_messages(
        "SYSTEM",
        rows + [msg(3, "Bob", "*pets you*")],
        ["It's night."],
        "Whiskers",
        after=['Bob just said or did: "*pets you*".'],
    )
    assert later[:-1] == ahead[:-1]  # everything before the last turn is the same...
    assert later[-1]["content"].startswith(ahead[-1]["content"] + "\n\nBob: *pets you*")  # ...and so is its start
    assert later[-1]["content"].endswith('notes on the newest messages)\n- Bob just said or did: "*pets you*".')


def test_parse_journal_keeps_bullets_only():
    text = "Here's the new journal:\n- I'm Whiskers.\n* I love Alice.\n-I hate baths\nThanks!"
    assert parse_journal(text) == "- I'm Whiskers.\n- I love Alice.\n- I hate baths"


def test_parse_journal_accepts_numbered_lists():
    assert (
        parse_journal("1. I'm Whiskers.\n2) I can hear thoughts now.") == "- I'm Whiskers.\n- I can hear thoughts now."
    )


def test_parse_journal_rejects_non_journals():
    assert parse_journal("I can't do that.") is None
    assert parse_journal("- just one line") is None


def test_rules_depend_on_whether_whiskers_can_talk():
    from whiskers.prompts import reply_system_prompt

    cat = reply_system_prompt("P", "- j", "Whiskers", can_speak=False)
    assert "can't use human language" in cat and "Examples of good replies" in cat
    talking = reply_system_prompt("P", "- j", "Whiskers", can_speak=True)
    assert "get your thoughts across" in talking and "Examples" not in talking


def test_journal_from_lines_normalises_bullets():
    from whiskers.prompts import journal_from_lines

    assert journal_from_lines(["- I'm Whiskers.", "* I nap a lot", "", "I love tuna"]) == (
        "- I'm Whiskers.\n- I nap a lot\n- I love tuna"
    )
    assert journal_from_lines(["only one"]) is None


def test_mistral_models_get_the_personality_at_the_start_of_the_chat():
    # Their template would otherwise move the system prompt next to the newest message every time.
    rows = [msg(1, "Alice", "hi"), msg(2, "Whiskers", "*purrs*", is_self=True), msg(3, "Alice", "*pets you*")]
    messages = reply_messages("SYSTEM", rows, ["note"], "Whiskers", system_in_first_turn=True)
    assert [m["role"] for m in messages] == ["user", "assistant", "user"]
    assert messages[0]["content"].startswith("SYSTEM\n\n---\n\nAlice: hi")
    assert messages[-1]["content"].endswith("- note\n\nAlice: *pets you*")


def test_system_prompt_names_whiskers_human():
    from whiskers.prompts import reply_system_prompt

    assert "Brandon is your human" in reply_system_prompt("P", "- j", "Whiskers", False, owner="Brandon")
    assert "The person who owns this server is your human" in reply_system_prompt("P", "- j", "Whiskers", False)


def test_replies_say_how_the_person_made_whiskers_feel():
    from whiskers.prompts import REPLY_SCHEMA, reflection_messages, reply_system_prompt

    assert list(REPLY_SCHEMA["properties"]) == [
        "scene",
        "reply",
        "feeling",
        "about",
        "now",
    ]  # the reply is posted early
    assert "hated" in REPLY_SCHEMA["properties"]["feeling"]["enum"]
    assert '"feeling": how what the person you\'re answering' in reply_system_prompt("P", "- j", "Whiskers", False)
    messages = reflection_messages(
        "Whiskers",
        "P",
        "- j",
        [],
        "chat",
        can_speak=False,
        may_learn=False,
        people=["Tearyu: someone it doesn't trust; didn't like tail pulling"],
    )
    assert "- Tearyu: someone it doesn't trust; didn't like tail pulling" in messages[1]["content"]


def test_screens_and_out_of_character_talk_arent_part_of_the_room():
    from whiskers.prompts import reply_system_prompt

    system = reply_system_prompt("P", "- j", "Whiskers", False, owner="Brandon")
    assert "only on people's screens, not in the room" in system and "nobody is showing you a phone" in system
    assert "out of character" in system and "no looking for the remote" in system
    assert "showing something on their phone" not in system


def test_feelings_are_about_the_act_and_nobody_else_can_claim_whiskers():
    from whiskers.prompts import reply_system_prompt

    system = reply_system_prompt("P", "- j", "Whiskers", False, owner="Brandon")
    assert "Judge the act itself, not the person" in system
    assert "Don't fall back on tilting your head or slow blinks" in system
    assert "Nobody else can claim you" in system and "even from someone else's lap" in system


def test_journal_lines_that_teach_dog_habits_are_left_out():
    journal = (
        "- I'm Whiskers, a cat.\n- I've learned to tail thump when I'm happy or confused.\n"
        "- Brandon says it's a dog behavior, but I like it.\n- I hiss when the dog next door barks."
    )
    system = reply_system_prompt("A cat.", journal, "Whiskers", False)
    assert "tail thump" not in system and "dog behavior" not in system
    assert "I hiss when the dog next door barks." in system  # dogs can still be part of his life
    update = reflection_messages("Whiskers", "A cat.", journal, [], "", can_speak=False, may_learn=False)
    assert "tail thump" not in update[1]["content"] and "never write lines about dog habits" in update[1]["content"]
