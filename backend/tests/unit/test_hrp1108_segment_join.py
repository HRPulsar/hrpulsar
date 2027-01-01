"""HRP-1108: a provider's segment is not a turn.

QA filed a Russian interview where nearly every few words were a segment
of their own and the speakers flipped from one to the next: Whisper (and
the servers that speak its API) cut every few seconds, mid-sentence, and
the role pass then guessed a speaker for each fragment. The fixture below
is Whisper's own answer for the first 108 s of the English demo recording
(synthetic interview), trimmed to the fields we read: 19 segments over 9
turns, three of them cut mid-sentence.
"""

from __future__ import annotations

import asyncio

import pytest
from app.modules.ai import decision_client as dc
from app.modules.recruitment.transcription_service import (
    SENTENCE_MAX_S,
    TURN_GAP_S,
    TURN_MAX_S,
    TranscriptSegment,
    _whisper_payload_to_result,
    join_segments,
)

WHISPER_RESPONSE = {
    "task": "transcribe",
    "language": "english",
    "duration": 90.2,
    "text": " Thanks for making time, Elena. I want to spend the first 20 minutes on a system design problem, then the rest on your background and questions for us. Sound good? Sounds good. Fire away. Imagine we need to build the merchant settlement pipeline. End of every day, we aggregate transactions for each merchant, compute payouts after fees, and trigger SIPA transfers. Walk me through how you'd design it. Okay. First question, what's the volume? Let's say 50,000 active merchants, 2 million transactions per day. And what's the SLA on the payout being available the next morning? Funds available by 9 a.m. local time, every business day. Right. So I'd think of this as three stages. Aggregation, settlement, transfer initiation. Each stage idempotent. The aggregation runs as a windowed stream job, not a midnight batch. That way, if it fails partway, we can resume from the last committed offset instead of restarting from scratch. For the data store, I'd use PostgreSQL for the settlement records and Kafka as the source of truth for transactions. Settlement records have a unique key, merchant ID plus settlement date. So retries are safe. How do you handle a partial failure during transfer initiation? Say we sent 30,000 transfers and then the SIPA gateway times out.",
    "segments": [
        {
            "id": 0,
            "seek": 0,
            "start": 0.0,
            "end": 5.8,
            "text": " Thanks for making time, Elena. I want to spend the first 20 minutes on a system design problem,",
        },
        {
            "id": 1,
            "seek": 0,
            "start": 5.8,
            "end": 10.28,
            "text": " then the rest on your background and questions for us. Sound good?",
        },
        {
            "id": 2,
            "seek": 0,
            "start": 10.28,
            "end": 13.08,
            "text": " Sounds good. Fire away.",
        },
        {
            "id": 3,
            "seek": 0,
            "start": 13.08,
            "end": 18.4,
            "text": " Imagine we need to build the merchant settlement pipeline. End of every day, we aggregate transactions",
        },
        {
            "id": 4,
            "seek": 0,
            "start": 18.4,
            "end": 24.64,
            "text": " for each merchant, compute payouts after fees, and trigger SIPA transfers. Walk me through",
        },
        {
            "id": 5,
            "seek": 0,
            "start": 24.64,
            "end": 26.84,
            "text": " how you'd design it.",
        },
        {
            "id": 6,
            "seek": 2684,
            "start": 26.84,
            "end": 31.24,
            "text": " Okay. First question, what's the volume?",
        },
        {
            "id": 7,
            "seek": 2684,
            "start": 31.24,
            "end": 36.16,
            "text": " Let's say 50,000 active merchants, 2 million transactions per day.",
        },
        {
            "id": 8,
            "seek": 2684,
            "start": 36.16,
            "end": 40.28,
            "text": " And what's the SLA on the payout being available the next morning?",
        },
        {
            "id": 9,
            "seek": 2684,
            "start": 40.28,
            "end": 43.92,
            "text": " Funds available by 9 a.m. local time, every business day.",
        },
        {
            "id": 10,
            "seek": 2684,
            "start": 43.92,
            "end": 52.02,
            "text": " Right. So I'd think of this as three stages. Aggregation, settlement, transfer initiation.",
        },
        {
            "id": 11,
            "seek": 5202,
            "start": 52.02,
            "end": 59.06,
            "text": " Each stage idempotent. The aggregation runs as a windowed stream job, not a midnight batch.",
        },
        {
            "id": 12,
            "seek": 5202,
            "start": 59.06,
            "end": 64.1,
            "text": " That way, if it fails partway, we can resume from the last committed offset instead of",
        },
        {
            "id": 13,
            "seek": 5202,
            "start": 64.1,
            "end": 67.14,
            "text": " restarting from scratch.",
        },
        {
            "id": 14,
            "seek": 5202,
            "start": 67.14,
            "end": 72.46,
            "text": " For the data store, I'd use PostgreSQL for the settlement records and Kafka as the source",
        },
        {
            "id": 15,
            "seek": 5202,
            "start": 72.46,
            "end": 79.18,
            "text": " of truth for transactions. Settlement records have a unique key, merchant ID plus settlement",
        },
        {
            "id": 16,
            "seek": 7918,
            "start": 79.18,
            "end": 82.18,
            "text": " date. So retries are safe.",
        },
        {
            "id": 17,
            "seek": 7918,
            "start": 82.18,
            "end": 87.44,
            "text": " How do you handle a partial failure during transfer initiation? Say we sent 30,000 transfers",
        },
        {
            "id": 18,
            "seek": 7918,
            "start": 87.44,
            "end": 90.2,
            "text": " and then the SIPA gateway times out.",
        },
    ],
}

IV, CA = "interviewer", "candidate"
# Who says each of the 19 segments, from the demo script.
TRUTH = [IV, IV, CA, IV, IV, IV, CA, IV, CA, IV, CA, CA, CA, CA, CA, CA, CA, IV, IV]
# The 9 turns those segments make.
TURNS = [IV, CA, IV, CA, IV, CA, IV, CA, IV]


def _whisper() -> list[TranscriptSegment]:
    return _whisper_payload_to_result(WHISPER_RESPONSE, provider="whisper").segments


def _seg(
    speaker: str, start: float, end: float, text: str = "words."
) -> TranscriptSegment:
    return TranscriptSegment(speaker=speaker, start=start, end=end, text=text)


def test_whisper_cuts_mid_sentence_and_the_sentences_come_back_whole():
    segments = _whisper()
    assert len(segments) == 19

    units = join_segments(segments, by_sentence=True)

    # The three cut sentences are whole again, every unit ends one.
    assert len(units) == 12
    assert all(u.text.endswith((".", "?", "!")) for u in units)
    assert units[2].text.startswith("Imagine we need")
    assert units[2].text.endswith("how you'd design it.")
    assert (units[2].start, units[2].end) == (segments[3].start, segments[5].end)


def test_a_sentence_unit_never_spans_two_speakers():
    """The speaker may change at any sentence end, so joining by sentence
    must not glue two voices into one unit the role pass then mislabels."""
    segments = _whisper()
    units = join_segments(segments, by_sentence=True)

    for unit in units:
        inside = {
            TRUTH[i] for i, s in enumerate(segments) if unit.start <= s.start < unit.end
        }
        assert len(inside) == 1, unit.text


def test_labelled_sentences_join_into_the_turns():
    units = join_segments(_whisper(), by_sentence=True)
    unit_roles = [IV, CA, IV, CA, IV, CA, IV, CA, CA, CA, CA, IV]
    labelled = [
        _seg("speaker_0" if role == IV else "speaker_1", u.start, u.end, u.text)
        for u, role in zip(units, unit_roles, strict=True)
    ]

    stored = join_segments(labelled)

    assert [("speaker_0" if t == IV else "speaker_1") for t in TURNS] == [
        s.speaker for s in stored
    ]
    # The candidate's long answer is one segment again.
    assert stored[7].text.startswith("Right. So I'd think")
    assert stored[7].text.endswith("So retries are safe.")


def test_join_keeps_voices_long_pauses_and_long_turns_apart():
    pause = TURN_GAP_S + 0.5
    segments = [
        _seg("speaker_0", 0.0, 2.0),
        _seg("speaker_1", 2.0, 4.0),  # another voice
        _seg("speaker_1", 4.0 + pause, 8.0),  # a long silence
        _seg("speaker_1", 8.0, 8.0 + TURN_MAX_S),  # past the length cap
    ]

    assert join_segments(segments) == segments


def test_join_keeps_the_lower_confidence():
    joined = join_segments(
        [
            TranscriptSegment("speaker_0", 0.0, 1.0, "Hello", confidence=0.9),
            TranscriptSegment("speaker_0", 1.2, 2.0, "there.", confidence=0.6),
        ]
    )

    assert [(s.text, s.start, s.end, s.confidence) for s in joined] == [
        ("Hello there.", 0.0, 2.0, 0.6)
    ]


def test_an_unpunctuated_transcript_is_not_glued_into_blocks():
    """Review 26.11: Whisper without punctuation left every fragment "open",
    and each one took the next in up to a minute - blocks with two voices in
    them, worse than the fragments. No sentences to find: left as it came."""
    fragments = [
        _seg("speaker_0", i * 3.0, i * 3.0 + 3.0, f"words of fragment {i}")
        for i in range(60)
    ]

    assert join_segments(fragments, by_sentence=True) == fragments


def test_an_open_sentence_takes_the_next_one_in_only_up_to_the_cap():
    open_run = [
        _seg("speaker_0", i * 4.0, i * 4.0 + 4.0, f"part {i} of one long thought")
        for i in range(10)
    ]
    closed = [
        _seg("speaker_0", 40.0 + i, 41.0 + i, f"Sentence {i}.") for i in range(12)
    ]

    units = join_segments(open_run + closed, by_sentence=True)

    assert all(u.end - u.start <= SENTENCE_MAX_S for u in units)
    assert len(units) == 2 + 1 + 11  # the open run in two, then the sentences


def test_a_sentence_ending_inside_a_quote_or_bracket_is_ended():
    units = join_segments(
        [
            _seg("speaker_0", 0.0, 2.0, 'He said "no."'),
            _seg("speaker_0", 2.0, 4.0, "Next question?"),
            _seg("speaker_0", 4.0, 6.0, "(That was it.)"),
            _seg("speaker_0", 6.0, 8.0, "Fine."),
        ],
        by_sentence=True,
    )

    assert len(units) == 4


def test_joining_leaves_the_diarized_flicker_from_the_qa_screenshot_alone():
    """The HRP-1108 screenshot (English stand-in for its Russian text): a
    diarizing provider alternated two speakers inside one person's speech,
    every piece already closed by a period. Joining fixes Whisper's cuts,
    not this - the flicker check below does."""
    flicker = [
        _seg("speaker_0", 0.0, 1.0, "To the mine."),
        _seg("speaker_1", 1.0, 2.0, "Uskovskaya at"),
        _seg("speaker_0", 2.0, 3.0, "That moment."),
        _seg("speaker_1", 3.0, 7.0, "I move everything as an electrician after that."),
        _seg("speaker_0", 7.0, 8.0, "Me practically."),
    ]

    assert join_segments(flicker) == flicker


# --- A diarization that flickers ----------------------------------------------

# English stand-in for SpeechKit's answer on the QA interview, 42:39-43:35,
# 45:25-45:46 and 46:09-46:36:
# the candidate asks his questions, the hiring manager answers at length -
# and SpeechKit hands the answer to its two speakers in turn, a few words
# each, every piece closed by a period of its own. Times as SpeechKit gave
# them.
FLICKER = [
    _seg("speaker_1", 2559.4, 2561.8, "Thank you. Alex, maybe you have questions?"),
    _seg("speaker_0", 2564.3, 2571.8, "Yes, I wanted to ask practical things."),
    _seg(
        "speaker_0",
        2571.9,
        2578.3,
        "What equipment do you use, and how do your planners work?",
    ),
    _seg("speaker_1", 2582.6, 2582.8, "Generally."),
    _seg("speaker_0", 2582.9, 2583.4, "Roughly."),
    _seg("speaker_1", 2583.6, 2585.3, "Our service has."),
    _seg("speaker_0", 2585.4, 2587.7, "Three sections."),
    _seg(
        "speaker_1",
        2587.7,
        2595.0,
        "One services the mining equipment, the self-propelled fleet.",
    ),
    _seg("speaker_0", 2596.9, 2597.3, "About."),
    _seg("speaker_1", 2597.4, 2598.3, "Sixty"),
    _seg("speaker_0", 2598.4, 2600.1, "Units."),
    _seg("speaker_1", 2600.1, 2600.7, "Without transport."),
    _seg("speaker_0", 2602.1, 2602.2, "Next."),
    _seg("speaker_1", 2602.4, 2602.8, "We have."),
    _seg("speaker_0", 2602.9, 2603.4, "A planning."),
    _seg("speaker_1", 2603.5, 2604.8, "Department."),
    _seg("speaker_0", 2604.9, 2606.4, "Planning everything."),
    _seg("speaker_1", 2606.5, 2608.0, "For all equipment."),
    _seg("speaker_0", 2615.3, 2616.4, "And reliability."),
    _seg("speaker_1", 2616.6, 2618.7, "Those are three."),
    _seg("speaker_0", 2621.5, 2622.3, "How split?"),
    _seg(
        "speaker_1", 2622.6, 2626.1, "The mine is the mine, the surface is the surface."
    ),
    _seg("speaker_0", 2631.4, 2633.4, "Under the head."),
    _seg("speaker_1", 2633.6, 2634.0, "Of service."),
    _seg("speaker_0", 2634.4, 2635.5, "Me personally."),
    _seg("speaker_0", 2725.9, 2726.5, "In particular."),
    _seg("speaker_1", 2726.6, 2726.9, "We started."),
    _seg("speaker_0", 2727.1, 2727.5, "Since last."),
    _seg("speaker_1", 2727.6, 2728.3, "Year, from."),
    _seg("speaker_0", 2728.8, 2729.5, "The start of last year."),
    _seg("speaker_1", 2732.0, 2737.0, "Three sections, each with a head of repairs."),
    _seg("speaker_0", 2737.0, 2739.7, "Right here."),
    _seg("speaker_1", 2739.7, 2741.2, "The head of planning."),
    _seg("speaker_0", 2741.4, 2741.6, "And"),
    _seg("speaker_1", 2741.7, 2743.0, "Reliability."),
    _seg("speaker_0", 2743.7, 2744.1, "It has no"),
    _seg("speaker_1", 2744.1, 2746.1, "Head, but it reports in full."),
    _seg("speaker_0", 2769.6, 2769.9, "Which."),
    _seg("speaker_1", 2769.9, 2771.0, "Handles failures."),
    _seg("speaker_0", 2771.1, 2774.5, "Directly, including the repair service."),
    _seg("speaker_1", 2774.6, 2775.7, "The quality of work and so on."),
    _seg("speaker_0", 2775.8, 2776.2, "Next."),
    _seg("speaker_0", 2778.0, 2778.5, "Two"),
    _seg("speaker_1", 2778.6, 2780.7, "More analytical, which handles."),
    _seg("speaker_0", 2781.4, 2782.8, "Strategy, roughly."),
    _seg("speaker_1", 2782.9, 2784.9, "Developing, changing the analysis."),
    _seg("speaker_1", 2786.4, 2787.8, "Of failures, why?"),
    _seg("speaker_0", 2787.9, 2788.5, "What caused them?"),
    _seg("speaker_1", 2788.6, 2793.1, "And so on, all of them, not only breakdowns."),
    _seg("speaker_0", 2793.0, 2793.2, "It."),
    _seg("speaker_1", 2793.2, 2794.5, "Downtime in general."),
    _seg("speaker_0", 2794.7, 2794.7, "With"),
    _seg("speaker_1", 2794.8, 2795.6, "What is behind it?"),
    _seg("speaker_0", 2796.0, 2796.5, "Analysis."),
]
# Who said each, by the recording: the manager, the candidate's question,
# then the manager's answer to the end.
FLICKER_TRUTH = [IV, CA, CA] + [IV] * (len(FLICKER) - 3)


def _honest_call(gap: float) -> list[TranscriptSegment]:
    """A 14-minute call diarized right: a greeting and a connection check,
    a block of quick questions in the middle, a goodbye - 14 switches
    between short segments, the rest long turns (review 27.11)."""
    segments: list[TranscriptSegment] = []
    t, speaker = 0.0, 0

    def say(text: str, seconds: float, pause: float) -> None:
        nonlocal t, speaker
        segments.append(_seg(f"speaker_{speaker}", t, t + seconds, text))
        t += seconds + pause
        speaker ^= 1

    for text in ("Hello?", "Hi, can you hear me?", "Yes.", "Can you see me?", "I can."):
        say(text, 1.0, gap)
    for _ in range(20):
        say("A long answer about the last project and the team.", 19.5, 0.8)
    for text in (
        "Do you drive?",
        "Yes.",
        "Relocation?",
        "No.",
        "Notice?",
        "Two weeks.",
    ):
        say(text, 1.0, gap)
    for _ in range(20):
        say("A long answer about the last project and the team.", 19.5, 0.8)
    for text in ("Thank you.", "Thanks.", "Bye.", "Bye-bye.", "Good day.", "You too."):
        say(text, 1.0, gap)
    return segments


def test_a_flickering_diarization_is_told_apart_from_people_taking_turns():
    from app.modules.recruitment.transcription_service import diarization_flickers

    assert diarization_flickers(FLICKER)
    # The same passage as AssemblyAI separated it: people taking turns.
    turns = [
        _seg("speaker_1", 2559.4, 2561.8, "Thank you. Alex, maybe you have questions?"),
        _seg("speaker_0", 2564.3, 2578.3, "Yes, I wanted to ask practical things."),
        _seg("speaker_1", 2582.6, 2635.5, "Generally our service has three sections."),
    ]
    assert not diarization_flickers(turns)
    # Whisper's demo answer with its true speakers.
    truthful = [
        _seg("speaker_0" if who == IV else "speaker_1", s.start, s.end, s.text)
        for s, who in zip(_whisper(), TRUTH, strict=True)
    ]
    assert not diarization_flickers(truthful)
    # Quick exchanges happen - "Can you hear me?" "Yes." - but a dozen of
    # them over an hour are people, not a flicker.
    hour = [
        _seg(f"speaker_{i % 2}", i * 300.0, i * 300.0 + 1.0, "Can you hear?")
        for i in range(13)
    ]
    assert not diarization_flickers(hour)


@pytest.mark.parametrize("gap", [0.0, 0.2, 0.8])
def test_an_honest_short_call_does_not_flicker(gap):
    """Review 27.11: the first rule - a count over the whole recording -
    flagged this call. Its 14 quick switches are under the threshold
    whatever the pause; the window has its own test below."""
    from app.modules.recruitment.transcription_service import diarization_flickers

    call = _honest_call(gap)
    assert len(call) == 57 and 13.5 < call[-1].end / 60 < 14.5
    assert not diarization_flickers(call)


def test_the_flicker_constants_are_the_measured_ones():
    """Chosen on the QA interview (56 min, every provider): SpeechKit's
    flicker reaches 32 such switches within 5 minutes, AssemblyAI and
    Deepgram 2 at most. 20 sits between them with room for quick honest
    exchanges; the tests around the threshold count from the constant, this
    one holds it."""
    from app.modules.recruitment import transcription_service as ts

    assert (
        ts.FLICKER_SHORT_S,
        ts.FLICKER_GAP_S,
        ts.FLICKER_WINDOW_S,
        ts.FLICKER_SWITCHES,
    ) == (2.0, 0.3, 300.0, 20)


def test_switches_are_counted_within_minutes_not_over_the_recording():
    """Two bursts of 11 short pieces back to back, six minutes apart: 20
    unpaused switches in the recording, never more than 10 within 5
    minutes - not a flicker."""
    from app.modules.recruitment.transcription_service import diarization_flickers

    bursts = _alternating(11, 1.0, 0.0) + _alternating(11, 1.0, 0.0, start=371.0)

    assert not diarization_flickers(bursts)


def _alternating(n: int, seconds: float, pause: float, start: float = 0.0):
    """``n`` segments, two voices in turn, ``seconds`` long, ``pause`` apart."""
    return [
        _seg(
            f"speaker_{i % 2}",
            start + i * (seconds + pause),
            start + i * (seconds + pause) + seconds,
            "Words.",
        )
        for i in range(n)
    ]


def test_short_segments_with_a_pause_between_them_are_people():
    """Enough short switches for a flicker, each after a half-second
    pause: people answering, not one voice cut at its breaths."""
    from app.modules.recruitment.transcription_service import (
        FLICKER_SWITCHES,
        diarization_flickers,
    )

    assert not diarization_flickers(_alternating(FLICKER_SWITCHES + 1, 1.0, 0.5))


def test_long_segments_back_to_back_are_turns():
    """Enough unpaused switches for a flicker, each between long turns."""
    from app.modules.recruitment.transcription_service import (
        FLICKER_SWITCHES,
        diarization_flickers,
    )

    assert not diarization_flickers(_alternating(FLICKER_SWITCHES + 1, 3.0, 0.0))


def test_quick_answers_flicker_only_past_the_threshold():
    """Review 27.11: questions of a second and a half answered within 0.2 s
    look like a flicker to the rule - the threshold is what keeps them
    people. One pair short of it they are; at it they are not (the known
    limit, in the comment on the constants)."""
    from app.modules.recruitment.transcription_service import (
        FLICKER_SWITCHES,
        diarization_flickers,
    )

    def pairs(n: int) -> list[TranscriptSegment]:
        segments: list[TranscriptSegment] = []
        for i in range(n):
            t = i * 4.7
            segments.append(_seg("speaker_0", t, t + 1.5, "Do you drive?"))
            segments.append(_seg("speaker_1", t + 1.7, t + 2.7, "Yes."))
        return segments

    assert not diarization_flickers(pairs(FLICKER_SWITCHES - 1))
    assert diarization_flickers(pairs(FLICKER_SWITCHES))


def test_a_panel_talking_over_each_other_flickers_only_past_the_threshold():
    """Three people cutting in on each other: short replies that start
    before the last one ended."""
    from app.modules.recruitment.transcription_service import (
        FLICKER_SWITCHES,
        diarization_flickers,
    )

    def panel(switches: int) -> list[TranscriptSegment]:
        return [
            _seg(f"speaker_{i % 3}", i * 1.5, i * 1.5 + 1.8, "Right, and")
            for i in range(switches + 1)
        ]

    assert not diarization_flickers(panel(FLICKER_SWITCHES - 1))
    assert diarization_flickers(panel(FLICKER_SWITCHES))


def test_a_flickering_transcript_goes_through_the_role_pass(monkeypatch):
    """The provider's speakers are dropped, the pieces read as one voice
    in sentences, and the role pass's speakers are joined into turns."""
    from dataclasses import replace

    from app.modules.recruitment import speaker_roles
    from app.modules.recruitment.speaker_roles import speaker_turns

    seen: list[list[TranscriptSegment]] = []

    def _roles(db, tenant_id, units, *, language=None):
        seen.append(units)
        return [
            replace(u, speaker="speaker_0" if FLICKER_TRUTH[i] == IV else "speaker_1")
            for i, u in enumerate(units)
        ]

    monkeypatch.setattr(speaker_roles, "label_speakers_sync", _roles)

    turns = speaker_turns(None, None, FLICKER)

    ((units,),) = [seen]
    assert {u.speaker for u in units} == {"speaker_0"}
    # "Sixty", "And", "It has no", "Two" and "With" leave their sentences
    # open and take the next piece in.
    assert len(units) == len(FLICKER) - 5
    # One turn for the manager's thanks, one for the candidate's question,
    # the manager's answer in turns split only at its pauses.
    assert [(t.speaker, t.start, t.end) for t in turns] == [
        ("speaker_0", 2559.4, 2561.8),
        ("speaker_1", 2564.3, 2578.3),
        ("speaker_0", 2582.6, 2608.0),
        ("speaker_0", 2615.3, 2618.7),
        ("speaker_0", 2621.5, 2626.1),
        ("speaker_0", 2631.4, 2635.5),
        ("speaker_0", 2725.9, 2729.5),
        ("speaker_0", 2732.0, 2746.1),
        ("speaker_0", 2769.6, 2796.5),
    ]


def test_without_a_role_answer_a_flickering_transcript_keeps_its_speakers(
    monkeypatch,
):
    from app.modules.recruitment import speaker_roles
    from app.modules.recruitment.speaker_roles import speaker_turns

    monkeypatch.setattr(speaker_roles, "label_speakers_sync", lambda *a, **k: None)

    assert speaker_turns(None, None, FLICKER) == join_segments(FLICKER)


def test_an_honest_diarization_never_reaches_the_role_pass(monkeypatch):
    from app.modules.recruitment import speaker_roles
    from app.modules.recruitment.speaker_roles import speaker_turns

    def _never(*a, **k):  # pragma: no cover - must not be reached
        raise AssertionError("the role pass ran on a sound diarization")

    monkeypatch.setattr(speaker_roles, "label_speakers_sync", _never)
    segments = [
        _seg("speaker_0", 0.0, 4.0, "Tell me about your last project."),
        _seg("speaker_1", 5.0, 9.0, "I led the payments migration."),
        _seg("speaker_1", 9.5, 12.0, "It took a year."),
    ]

    assert speaker_turns(None, None, segments) == join_segments(segments)


# --- Through the interview task ------------------------------------------------


@pytest.mark.asyncio
async def test_transcription_stores_turns_not_fragments(db, tenant, user, monkeypatch):
    """Whisper's fragments go to the role pass as whole sentences, and the
    transcript is stored as turns with the right speakers."""
    from app.config import settings as app_settings
    from app.modules.recruitment import media_prep
    from app.modules.recruitment import transcription_service as ts
    from app.modules.recruitment.models import Interview, InterviewSegment
    from app.modules.recruitment.tasks import transcribe_interview_task
    from sqlalchemy import select

    from tests.conftest import TEST_DB_URL
    from tests.unit.test_recruitment_consent_gate import TestWorkerStagesNeedConsent

    monkeypatch.setattr(app_settings, "database_url", TEST_DB_URL)
    monkeypatch.setattr(app_settings, "demo_ai_killswitch", False)
    pair = await TestWorkerStagesNeedConsent()._with_media(db, tenant, user)
    monkeypatch.setattr(ts, "get_transcription_chain_sync", lambda *_a: ["whisper"])
    monkeypatch.setattr(
        "app.core.s3.get_presigned_url", lambda *_a, **_kw: "http://s3/x"
    )
    monkeypatch.setattr(media_prep, "fetch_to_file", lambda _url, path: path)
    monkeypatch.setattr(media_prep, "extract_audio", lambda *_a: None)

    async def whisper(*_a, **_kw):
        return _whisper_payload_to_result(WHISPER_RESPONSE, provider="whisper"), ""

    monkeypatch.setattr(ts, "transcribe_with_chain", whisper)
    unit_roles = [IV, CA, IV, CA, IV, CA, IV, CA, CA, CA, CA, IV]
    fake = dc.FakeDecisionProvider(
        answers={
            f"t{i}": {
                "type": "choice",
                "choice": role,
                "probabilities": {
                    role: 0.97,
                    ({IV: CA, CA: IV}[role]): 0.02,
                    "unclear": 0.01,
                },
                "confidence": 0.96,
            }
            for i, role in enumerate(unit_roles)
        }
    )
    monkeypatch.setattr(dc, "resolve_provider_sync", lambda db, tenant_id: fake)
    dc._breakers.clear()
    notices: list[dict] = []
    monkeypatch.setattr(
        "app.modules.recruitment.notifications.notify_sync",
        lambda _db, **kwargs: notices.append(kwargs),
    )

    result = await asyncio.to_thread(
        transcribe_interview_task.run, str(pair["interview_id"]), str(tenant.id)
    )

    assert result["status"] == "completed"
    # HRP-1422: the notice names the candidate, not "Transcript ready: None".
    (notice,) = notices
    interview = await db.get(Interview, pair["interview_id"])
    assert notice["event"] == "recruitment.interview.transcript_ready"
    assert (
        notice["context"]["candidate_name"]
        == interview.candidate_vacancy.candidate.full_name
    )
    # The role pass read 12 sentences, not 19 fragments.
    ((state, questions),) = fake.calls
    assert len(state["turns"]) == len(questions) == 12
    rows = (
        (
            await db.execute(
                select(InterviewSegment)
                .where(InterviewSegment.interview_id == pair["interview_id"])
                .order_by(InterviewSegment.start_sec)
            )
        )
        .scalars()
        .all()
    )
    assert [r.speaker for r in rows] == [
        "speaker_0" if t == IV else "speaker_1" for t in TURNS
    ]


@pytest.mark.asyncio
async def test_a_flickering_diarization_is_stored_with_the_role_pass_speakers(
    db, tenant, user, monkeypatch
):
    """Through the interview task: SpeechKit's flicker reaches the role
    pass as one voice, and the stored turns carry its speakers."""
    from app.config import settings as app_settings
    from app.modules.recruitment import media_prep
    from app.modules.recruitment import transcription_service as ts
    from app.modules.recruitment.models import Interview, InterviewSegment
    from app.modules.recruitment.tasks import transcribe_interview_task
    from sqlalchemy import select

    from tests.conftest import TEST_DB_URL
    from tests.unit.test_recruitment_consent_gate import TestWorkerStagesNeedConsent

    monkeypatch.setattr(app_settings, "database_url", TEST_DB_URL)
    monkeypatch.setattr(app_settings, "demo_ai_killswitch", False)
    pair = await TestWorkerStagesNeedConsent()._with_media(db, tenant, user)
    monkeypatch.setattr(
        ts, "get_transcription_chain_sync", lambda *_a: ["yandex_speechkit"]
    )
    monkeypatch.setattr(
        "app.core.s3.get_presigned_url", lambda *_a, **_kw: "http://s3/x"
    )
    monkeypatch.setattr(media_prep, "fetch_to_file", lambda _url, path: path)
    monkeypatch.setattr(media_prep, "extract_audio", lambda *_a: None)

    async def speechkit(*_a, **_kw):
        return ts.TranscriptionResult(
            full_text=" ".join(s.text for s in FLICKER),
            segments=list(FLICKER),
            language=None,
            duration_seconds=FLICKER[-1].end,
            provider="yandex_speechkit",
        ), ""

    monkeypatch.setattr(ts, "transcribe_with_chain", speechkit)
    # Five pieces leave their sentences open: five roles fewer than pieces.
    unit_roles = FLICKER_TRUTH[:-5]
    fake = dc.FakeDecisionProvider(
        answers={
            f"t{i}": {
                "type": "choice",
                "choice": role,
                "probabilities": {
                    role: 0.97,
                    ({IV: CA, CA: IV}[role]): 0.02,
                    "unclear": 0.01,
                },
                "confidence": 0.96,
            }
            for i, role in enumerate(unit_roles)
        }
    )
    monkeypatch.setattr(dc, "resolve_provider_sync", lambda db, tenant_id: fake)
    dc._breakers.clear()

    result = await asyncio.to_thread(
        transcribe_interview_task.run, str(pair["interview_id"]), str(tenant.id)
    )

    assert result["status"] == "completed"
    ((state, questions),) = fake.calls
    assert len(state["turns"]) == len(questions) == len(FLICKER) - 5
    rows = (
        (
            await db.execute(
                select(InterviewSegment)
                .where(InterviewSegment.interview_id == pair["interview_id"])
                .order_by(InterviewSegment.start_sec)
            )
        )
        .scalars()
        .all()
    )
    assert [r.speaker for r in rows] == ["speaker_0", "speaker_1"] + ["speaker_0"] * 7
    interview = (
        await db.execute(
            select(Interview)
            .where(Interview.id == pair["interview_id"])
            .execution_options(populate_existing=True)
        )
    ).scalar_one()
    assert interview.transcription_provider == "yandex_speechkit"
