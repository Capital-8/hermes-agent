"""Quoted literal argument words for :mod:`approval.detection.patterns` (detection-only, no approval state).

The shell removes the quotes around ``'-rf'`` before ``rm`` sees its argv, but the dangerous,
hardline and ``approvals.deny`` patterns anchor flags and paths on whitespace, so a quoted
argument reached them with a leading quote and matched nothing (#131539). This module yields one
extra detection variant with those quotes removed; main's variants are untouched.
"""

import bisect
import functools
import re

from approval.detection.grep_spans import _grep_safe_detection_variant
from approval.detection.parser_budget import _scan_shell
from approval.detection.quoted_newlines import _mask_quoted_newlines
from approval.detection.wrappers import literal_heredoc_bodies

# Unquoted characters that end a shell word.
_WORD_BREAKS = frozenset(" \t\r\n;&|()<>")
# Characters a quote around them never changes (`_SIMPLE_SHELL_LITERAL_RE`'s class): no whitespace,
# glob, `~`, `$`, backslash, brace or separator.
_LITERAL_CHAR = re.compile(r"[A-Za-z0-9_./:@%+=,-]")
_HEREDOC_OPERATOR_RE = re.compile(r"<<-?[ \t]*")
# An argument's ownership check reads at most this much of its command on each side (cut at the first
# separator), and runs at most this many times per command; past the cap arguments keep their quotes, as on main.
_OWNER_SPAN_CHARS = 256
_OWNER_CHECKS = 16
# A literal-only quoted span, unquoted the way the lift would (the probe reads the planned rewrite).
_LITERAL_SPAN_RE = re.compile(r"'([A-Za-z0-9_./:@%+=,-]*)'|\"([A-Za-z0-9_./:@%+=,-]*)\"")
_SEPARATOR = frozenset(";&|\n")
# find's program-running actions: the word after one is the program find runs (`find . -exec 'rm' -rf {} +`).
_PROGRAM_WORD_RE = re.compile(r"[^\s;&|()<>]*")
_FIND_EXEC_ACTION_RE = re.compile(r"(?<!\S)-(?:exec|execdir|ok|okdir)[ \t]+$")


def _separator_offsets(command: str, start: int = 0, end: int | None = None, offsets: list[int] | None = None) -> list[int]:
    """Offsets of every unquoted separator, in order: one pass of the shared shell scanner, and a
    substitution inside double quotes (`"$(find . -name "a;b" ...)"`) is scanned with its own quote state."""
    offsets = [] if offsets is None else offsets
    for kind, i, j, quote in _scan_shell(command, start, end, subst="q", comments=True):
        if kind == "subst" and j is not None:
            _separator_offsets(command, i + (2 if command.startswith("$(", i) else 1), j - 1, offsets)
        elif kind == "char" and quote is None and command[i] in _SEPARATOR:
            offsets.append(i)
    return offsets


def _lifted(text: str) -> str:
    return _LITERAL_SPAN_RE.sub(lambda match: match.group(1) or match.group(2) or "", text)


class _ArgumentOwnership:
    """Which words a lift may unquote: command words always, flags (``'-rf'``) always, and any other
    argument only when its owning command gives it a meaning of its own.

    The detector's patterns match a program name anywhere (main refuses the bare ``find . -name rm
    -print``), so the quoted ``find . -name 'rm' -print`` is data owned by ``find`` that lifting would
    turn into an ``rm`` command. An argument is lifted when its own rewritten text (read past a
    non-command prefix) yields no finding, or when its owning command word adds a finding to it
    (``systemctl 'stop' x``, ``docker 'rm' --force x``, ``sed -i x '/etc/hosts'``); otherwise it keeps
    its quotes and main's verdict (``echo 'rm' -rf``, ``git log --grep 'rm' --reverse``).
    """

    def __init__(self, command: str, command_word_spans, findings):
        self._command = command
        self._words = functools.cache(lambda: sorted(word_start for word_start, _, _ in command_word_spans(command)))
        self._word_set = functools.cache(lambda: frozenset(self._words()))
        self._separators = functools.cache(lambda: _separator_offsets(command))
        self._findings = findings
        self._verdicts: dict[int, bool] = {}

    def _segment_end(self, pos: int) -> int:
        """Offset of the first unquoted separator after *pos* (the command's length when none)."""
        separators = self._separators()
        index = bisect.bisect_right(separators, pos)
        return separators[index] if index < len(separators) else len(self._command)

    def _owner(self, word: int) -> int | None:
        """Start of the command word that owns the argument at *word*: the nearest one before it with no
        unquoted separator between, at any distance."""
        starts = self._words()
        index = bisect.bisect_left(starts, word) - 1
        return starts[index] if index >= 0 and self._segment_end(starts[index]) >= word else None

    def _owner_prefix(self, owner: int, word: int) -> str:
        """The owning command word and the text just before *word* (bounded), as the rewrite reads them."""
        program_end = _PROGRAM_WORD_RE.match(self._command, owner).end()
        gap = self._command[max(program_end, word - _OWNER_SPAN_CHARS):word]
        return _lifted(self._command[owner:program_end] + (" " if gap[:1] not in ("", " ") else "") + gap)

    def is_command_word(self, word: int) -> bool:
        if word in self._word_set():
            return True
        # The program a find action runs is a command word too, only when find owns the action.
        if not _FIND_EXEC_ACTION_RE.search(_lifted(self._command[max(0, word - 24):word])):
            return False
        owner = self._owner(word)
        if owner is None:
            return False
        program = _lifted(_PROGRAM_WORD_RE.match(self._command, owner).group())
        return program.rsplit("/", 1)[-1].lower() == "find"

    def lifts_argument(self, word: int) -> bool:
        """True when the argument word at offset *word* may be unquoted."""
        if word not in self._verdicts:
            if len(self._verdicts) >= _OWNER_CHECKS:
                return False
            tail = _lifted(self._command[word:min(self._segment_end(word), word + _OWNER_SPAN_CHARS)])
            alone = self._findings("x " + tail)
            owner = self._owner(word)
            owned = self._findings(self._owner_prefix(owner, word) + tail) if alone and owner is not None else alone
            self._verdicts[word] = not alone or bool(owned - alone)
        return self._verdicts[word]


def _unquote_literal_spans(command: str, owner: _ArgumentOwnership, start: int = 0, end: int | None = None) -> str:
    """Drop the quotes around each quoted span that holds only plain literal characters.

    Only spans made of ``_LITERAL_CHAR`` are unquoted, so the result has the words and meaning of the
    original and quoted prose stays quoted. Only a span that opens its word, sits in a flag word
    (``-r'f'``, ``--'hard'``) or in a command word (``k'ill'``) is lifted, and a word-opening span of
    any other argument only when *owner* keeps it an argument: a splice inside an ordinary argument
    (``kick"start"``) and a quoted program name given as data (``find -name 'rm'``) keep main's
    verdict. A heredoc delimiter keeps its quotes (they make the body literal).
    Substitutions inside double quotes are executable and recursed into.
    """
    delimiters = {match.end() for match in _HEREDOC_OPERATOR_RE.finditer(command, start, len(command) if end is None else end)}
    out: list[str] = []
    # head: the current word's first content char; word: its start offset (None between words).
    opened, literal, argument, head, word = 0, False, False, "", None
    for kind, i, j, quote in _scan_shell(command, start, end, subst="q", comments=True):
        word_break = quote is None and kind == "char" and command[i] in _WORD_BREAKS
        continuation = kind == "esc" and command[i + 1] == "\n"  # removed by the shell, not a char
        if word is None and not word_break and not continuation:
            word = i
        if kind == "quote":
            if quote is None:
                opened = len(out)
                argument = head == "" and not owner.is_command_word(word)
                literal = word not in delimiters and (head in ("", "-") or owner.is_command_word(word))
                out.append(command[i])
            elif literal and len(out) > opened + 1 and (
                    not argument or out[opened + 1].startswith("-") or owner.lifts_argument(word)):
                out[opened] = ""
            else:
                out.append(command[i])
            continue
        if kind == "subst" and j is not None:
            body_start = i + (2 if command.startswith("$(", i) else 1)
            out += [command[i:body_start], _unquote_literal_spans(command, owner, body_start, j - 1), command[j - 1:j]]
        else:
            out.append(command[i:j])
        if quote and (kind != "char" or not _LITERAL_CHAR.fullmatch(command[i])):
            literal = False
        if word_break:
            head, word = "", None
        elif not head and not continuation:
            head = command[i]
    return "".join(out)


def unquoted_literal_variant(command: str, normalize, mark_starts, command_word_spans, findings) -> str:
    """Quoted literal arguments (``rm '-rf' /``, ``kill -9 '-1'``, ``git reset "--hard"``) as the
    command receives them, or ``""`` when nothing unquotes. Unquoted on the RAW quote state after
    grep PCRE operands are masked, so the quoted-data guards keep holding; command words already
    have their own deobfuscation pass, this covers the argument words that pass leaves alone.
    *normalize*, *mark_starts*, *command_word_spans* and *findings* are the detector's own normalizer,
    command-start marker, command-word iterator and pattern-match description set."""
    if "'" not in command and '"' not in command:
        return ""
    grep_raw, _ = _grep_safe_detection_variant(_mask_quoted_newlines(command))
    owner = _ArgumentOwnership(grep_raw, command_word_spans, findings)
    # A quoted-delimiter heredoc fed to a non-shell is literal data: its quotes stay, and no command
    # starts are marked inside it.
    pieces, bodies, cursor, size = [], [], 0, 0
    for body_start, body_end in literal_heredoc_bodies(grep_raw):
        pieces.append(_unquote_literal_spans(grep_raw, owner, cursor, body_start))
        size += len(pieces[-1])
        bodies.append((size, size + body_end - body_start))  # the body's offsets in the unquoted text
        pieces.append(grep_raw[body_start:body_end])
        size, cursor = bodies[-1][1], body_end
    unquoted = "".join(pieces) + _unquote_literal_spans(grep_raw, owner, cursor)
    if unquoted == grep_raw:
        return ""
    return normalize(mark_starts(unquoted, marker=" \n", skip=bodies))
