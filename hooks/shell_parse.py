"""A small shell reader for the Bash hooks.

It splits a command line into simple commands. Quotes, here-docs, comments,
line continuations, subshells, command substitutions, parameter expansions,
arithmetic, arrays, `case` patterns and `[[ ]]` tests are all read by the same
character-by-character lexer, so text inside a string or a here-doc is never
mistaken for a command and no second scan runs over the raw text.

It reads the text; it does not expand it. A command built from variables, an
alias, or a script passed to `sh -c` is not seen. These hooks are guardrails
for a cooperative agent, not a sandbox.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from typing import Dict, Iterator, List, Optional, Set, Tuple

OPEN = "open"
CLOSE = "close"
COMMAND = "command"
FUNCTION = "function"

# Stands in a word's text for a substitution or arithmetic whose value is unknown.
UNKNOWN_VALUE = "\x00"

_ASSIGNMENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*(\[[^\]]*\])?\+?=")
_ARRAY_START = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*(\[[^\]]*\])?\+?=$")
_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_FD_PREFIX = re.compile(r"^(\d+|\{[A-Za-z_][A-Za-z0-9_]*\})$")
_RESERVED = {
    "if",
    "then",
    "elif",
    "else",
    "do",
    "while",
    "until",
    "!",
    "{",
    "time",
    "coproc",
}
_WORD_END = " \t\r\n;&|<>()"
_OPERATORS = (";;&", ";;", ";&", "&&", "||", "|&", ";", "&", "|")
_CASE_BREAKS = {";;", ";&", ";;&"}
_EXTGLOB_PREFIXES = "!@?*+"

# wrapper -> (options that take a value, positional arguments before the command)
_WRAPPERS: Dict[str, Tuple[Set[str], int]] = {
    "command": (set(), 0),
    "builtin": (set(), 0),
    "exec": ({"-a"}, 0),
    "nohup": (set(), 0),
    "env": ({"-u", "--unset", "-C", "--chdir"}, 0),
    "xargs": (
        {
            "-I",
            "-J",
            "-n",
            "-P",
            "-L",
            "-R",
            "-s",
            "-d",
            "-E",
            "-a",
            "--max-args",
            "--max-procs",
        },
        0,
    ),
    "timeout": ({"-k", "--kill-after", "-s", "--signal"}, 1),
    "nice": ({"-n", "--adjustment"}, 0),
    "ionice": ({"-c", "-n", "-p"}, 0),
    "stdbuf": ({"-i", "-o", "-e"}, 0),
    "caffeinate": ({"-t", "-w"}, 0),
}


class ParseError(ValueError):
    """The command has an unterminated quote or substitution."""


@dataclass
class Word:
    text: str
    is_operator: bool = False
    quoted: bool = False
    nested: List["Event"] = field(default_factory=list)


@dataclass
class Event:
    kind: str
    words: List[Word] = field(default_factory=list)
    terminator: str = ""
    name: str = ""


@dataclass
class Simple:
    """A simple command with reserved words, assignments and wrappers removed."""

    program: str
    args: List[str]
    redirects: List[Tuple[str, str]]


def strip_leading(words: List[Word]) -> List[Word]:
    """Drop the words that come before a command: `if`, `do`, `function NAME`, `coproc NAME {`."""
    index = 0
    while index < len(words) and not words[index].quoted:
        text = words[index].text
        following = [w.text for w in words[index + 1 : index + 3]]
        if text == "function":
            index += 2
        elif text == "coproc" and following[1:] == ["{"]:
            index += 2
        elif text == "time" and following[:1] == ["-p"]:
            index += 2
        elif text in _RESERVED:
            index += 1
        else:
            break
    return words[index:]


def _wrap(nested: List[Event]) -> List[Event]:
    return [Event(OPEN), *nested, Event(CLOSE)] if nested else []


class _Lexer:
    def __init__(self, text: str, pos: int = 0, until_paren: bool = False) -> None:
        self.text = text
        self.pos = pos
        self.until_paren = until_paren
        self.events: List[Event] = []
        self.words: List[Word] = []
        self.current: Optional[Word] = None
        self.heredocs: List[Tuple[str, bool, bool]] = []
        self.case_states: List[str] = []
        self.in_test = False
        self.depth = 0

    # ---- driver -------------------------------------------------------

    def run(self) -> List[Event]:
        while self.pos < len(self.text):
            if self._at_case_pattern():
                self._skip_case_pattern()
                continue
            char = self.text[self.pos]
            if (
                self.until_paren
                and char == ")"
                and self.depth == 0
                and not self.in_test
            ):
                self._end_command("")
                self.pos += 1
                return self.events
            self._step(char)
        if self.until_paren:
            raise ParseError("unterminated command substitution")
        self._end_command("")
        return self.events

    def _step(self, char: str) -> None:
        if char == "\\":
            self._backslash()
        elif char == "'":
            self._single_quote(self._word())
        elif char == '"':
            self._double_quote(self._word())
        elif char == "`":
            self._backtick(self._word())
        elif char == "$":
            self._dollar(self._word())
        elif self.in_test:
            self._step_in_test(char)
        elif char in " \t\r":
            self._end_word()
            self.pos += 1
        elif char == "#" and self.current is None:
            self._skip_line()
        elif (
            char == "[" and self.current is not None and _NAME.match(self.current.text)
        ):
            self._subscript(self.current)
        elif char in "<>" or self.text.startswith("&>", self.pos):
            self._redirect()
        elif char == "\n":
            self._end_command("\n")
            self.pos += 1
            self._consume_heredocs()
        elif char in ";&|":
            self._separator()
        elif char == "(":
            self._open_paren()
        elif char == ")":
            self._end_command("")
            self.events.append(Event(CLOSE))
            self.depth = max(0, self.depth - 1)
            self.pos += 1
        else:
            self._literal(char)

    def _step_in_test(self, char: str) -> None:
        """Inside [[ ]]: ( ) < > | & are operators of the test, and a newline is a space."""
        if self.current is None and self.text.startswith("]]", self.pos):
            self.words.append(Word("]]"))  # `]]&&` has no space before the operator
            self.pos += 2
            self.in_test = False
        elif char in " \t\r\n":
            self._end_word()
            self.pos += 1
        else:
            self._literal(char)

    # ---- words and commands ------------------------------------------

    def _word(self) -> Word:
        if self.current is None:
            self.current = Word("")
        return self.current

    def _literal(self, char: str) -> None:
        self._word().text += char
        self.pos += 1

    def _end_word(self) -> None:
        word = self.current
        if word is None:
            return
        self.current = None
        self.words.append(word)
        if word.quoted:
            return
        first = len(strip_leading(self.words)) == 1
        if first and word.text == "[[":
            self.in_test = True
        elif first and word.text == "case":
            self.case_states.append("header")
        elif first and word.text == "esac" and self.case_states:
            self.case_states.pop()  # a last clause without `;;`
        elif (
            word.text == "in" and self.case_states and self.case_states[-1] == "header"
        ):
            self.case_states[-1] = "pattern"
            self._end_command("")

    def _end_command(self, terminator: str) -> None:
        self._end_word()
        if self.words:
            self.events.append(Event(COMMAND, self.words, terminator))
            self.words = []
        self.in_test = False

    def _separator(self) -> None:
        operator = next(op for op in _OPERATORS if self.text.startswith(op, self.pos))
        self.pos += len(operator)
        self._end_command(operator)
        if (
            operator in _CASE_BREAKS
            and self.case_states
            and self.case_states[-1] == "body"
        ):
            self.case_states[-1] = "pattern"

    def _subscript(self, word: Word) -> None:
        """name[...]: the subscript is an expression, so `<<` in it is not a here-doc."""
        end = self.text.find("]", self.pos)
        if end < 0:
            self._literal("[")
            return
        word.text += self.text[self.pos : end + 1]
        self.pos = end + 1

    # ---- quoting ------------------------------------------------------

    def _backslash(self) -> None:
        following = self.text[self.pos + 1 : self.pos + 2]
        if following != "\n":  # backslash-newline is a line continuation
            word = self._word()
            word.text += following
            word.quoted = True
        self.pos += 2

    def _single_quote(self, word: Word) -> None:
        end = self.text.find("'", self.pos + 1)
        if end < 0:
            raise ParseError("unterminated single quote")
        word.text += self.text[self.pos + 1 : end]
        word.quoted = True
        self.pos = end + 1

    def _ansi_quote(self, word: Word) -> None:
        """$'...': backslash escapes are honored, so \\' does not end the string."""
        word.quoted = True
        self.pos += 2
        while self.pos < len(self.text):
            char = self.text[self.pos]
            if char == "'":
                self.pos += 1
                return
            step = 2 if char == "\\" else 1
            word.text += self.text[self.pos + step - 1 : self.pos + step]
            self.pos += step
        raise ParseError("unterminated $'...' quote")

    def _double_quote(self, word: Word) -> None:
        word.quoted = True
        self.pos += 1
        while self.pos < len(self.text):
            char = self.text[self.pos]
            if char == '"':
                self.pos += 1
                return
            if char == "\\" and self.pos + 1 < len(self.text):
                word.text += self.text[self.pos + 1]
                self.pos += 2
            elif char == "`":
                self._backtick(word)
            elif char == "$":
                self._dollar(word, in_double_quote=True)
            else:
                word.text += char
                self.pos += 1
        raise ParseError("unterminated double quote")

    # ---- substitutions and expansions --------------------------------

    def _dollar(self, word: Word, in_double_quote: bool = False) -> None:
        arithmetic_end = (
            self._arithmetic_end(self.pos + 1)
            if self.text.startswith("$((", self.pos)
            else None
        )
        if arithmetic_end is not None:
            word.nested.extend(self._substitutions_in(self.pos + 3, arithmetic_end - 2))
            word.text += UNKNOWN_VALUE
            self.pos = arithmetic_end
        elif self.text.startswith("$(", self.pos):
            inner = _Lexer(self.text, self.pos + 2, until_paren=True)
            word.nested.extend(inner.run())
            self.pos = inner.pos
            word.text += UNKNOWN_VALUE
        elif self.text.startswith("${", self.pos):
            self._parameter(word, in_double_quote)
        elif self.text.startswith("$[", self.pos):
            end = self.text.find("]", self.pos)
            self.pos = len(self.text) if end < 0 else end + 1
            word.text += UNKNOWN_VALUE
        elif self.text.startswith("$'", self.pos) and not in_double_quote:
            self._ansi_quote(word)
        else:
            word.text += "$"
            self.pos += 1

    def _parameter(self, word: Word, in_double_quote: bool) -> None:
        """${...}: one word. `#`, `(`, `<<` and quotes inside it belong to the expansion."""
        word.text += "${"
        self.pos += 2
        while self.pos < len(self.text):
            char = self.text[self.pos]
            if char == "}":
                word.text += "}"
                self.pos += 1
                return
            if char == "\\":
                word.text += self.text[self.pos + 1 : self.pos + 2]
                self.pos += 2
            elif char == "'" and not in_double_quote:
                self._single_quote(word)
            elif char == '"':
                self._double_quote(word)
            elif char == "`":
                self._backtick(word)
            elif char == "$":
                self._dollar(word, in_double_quote)
            else:
                word.text += char
                self.pos += 1
        raise ParseError("unterminated ${...}")

    def _backtick(self, word: Word) -> None:
        end = self.pos + 1
        while end < len(self.text) and self.text[end] != "`":
            end += 2 if self.text[end] == "\\" else 1
        if end >= len(self.text):
            raise ParseError("unterminated backtick")
        body = self.text[self.pos + 1 : end].replace(
            "\\`", "`"
        )  # nested backticks are escaped
        word.nested.extend(_Lexer(body).run())
        word.text += UNKNOWN_VALUE
        self.pos = end + 1

    def _arithmetic_end(self, start: int) -> Optional[int]:
        """Index just past `((...))` opening at start, or None when it is not arithmetic.

        `((a) | b)` is two nested subshells: its outer `)` does not directly
        follow the inner one, so it does not end in `))`.
        """
        depth = 0
        inner_close = -1
        for index in range(start, len(self.text)):
            char = self.text[index]
            if char == "(":
                depth += 1
            elif char == ")":
                depth -= 1
                if depth == 1:
                    inner_close = index
                elif depth == 0:
                    return index + 1 if inner_close == index - 1 else None
        return None

    def _substitutions_in(self, start: int, end: int) -> List[Event]:
        """Arithmetic holds no commands of its own, but $(...) inside it still runs."""
        return _Lexer(self.text[start:end]).scan_substitutions()

    # ---- parentheses --------------------------------------------------

    def _open_paren(self) -> None:
        command = strip_leading(self.words)
        at_start = self.current is None and (not command or command[-1].text == "for")
        word = self.current
        arithmetic_end = (
            self._arithmetic_end(self.pos)
            if at_start and self.text.startswith("((", self.pos)
            else None
        )
        if arithmetic_end is not None:
            if command:  # `for ((...)) do cmd`: the loop header is not a command
                self.words.pop()
            self.events.extend(self._substitutions_in(self.pos + 2, arithmetic_end - 2))
            self.pos = arithmetic_end
        elif word is not None and not word.quoted and _ARRAY_START.match(word.text):
            self._read_array(word)
        elif (
            word is not None
            and not word.quoted
            and word.text[-1:] in _EXTGLOB_PREFIXES
            and word.text[-1:]
        ):
            self._read_extglob(word)
        elif self._is_function_definition(command):
            name = (self.current or command[0]).text
            self.current, self.words = None, []
            self.pos = self.text.index(")", self.pos) + 1
            self.events.append(Event(FUNCTION, name=name))
        else:
            self._end_command("")
            self.events.append(Event(OPEN))
            self.depth += 1
            self.pos += 1

    def _is_function_definition(self, command: List[Word]) -> bool:
        count = len(command) + (1 if self.current is not None else 0)
        rest = self.text[self.pos + 1 :].lstrip(" \t")
        return count == 1 and rest.startswith(")")

    def _read_extglob(self, word: Word) -> None:
        """!(a|b), @(a|b) and friends are patterns, not subshells."""
        depth = 0
        while self.pos < len(self.text):
            char = self.text[self.pos]
            word.text += char
            self.pos += 1
            depth += {"(": 1, ")": -1}.get(char, 0)
            if depth == 0:
                return
        raise ParseError("unterminated pattern")

    def _read_array(self, word: Word) -> None:
        """name=(...): the elements are data, but substitutions in them still run."""
        self.pos += 1
        while self.pos < len(self.text):
            char = self.text[self.pos]
            if char == ")":
                self.pos += 1
                word.text += UNKNOWN_VALUE
                return
            if char == "\\":
                self.pos += 2
            elif char == "#" and self.text[self.pos - 1] in " \t\n(":
                self._skip_line()
            elif char == "'":
                self._single_quote(word)
            elif char == '"':
                self._double_quote(word)
            elif char == "`":
                self._backtick(word)
            elif char == "$":
                self._dollar(word)
            else:
                self.pos += 1
        raise ParseError("unterminated array")

    # ---- case patterns ------------------------------------------------

    def _at_case_pattern(self) -> bool:
        waiting = bool(self.case_states) and self.case_states[-1] == "pattern"
        return waiting and self.current is None and not self.words

    def _skip_blank(self) -> None:
        while self.pos < len(self.text):
            char = self.text[self.pos]
            if char == "\n":
                self.pos += 1
                self._consume_heredocs()  # a here-doc opened on the `;;` line
            elif char in " \t\r":
                self.pos += 1
            elif char == "#":
                self._skip_line()
            else:
                return

    def _skip_case_pattern(self) -> None:
        """Skip `pattern)`: it is matched against a value, but substitutions in it still run."""
        self._skip_blank()
        after = self.text[self.pos + 4 : self.pos + 5]
        if self.text.startswith("esac", self.pos) and (not after or after in _WORD_END):
            self.case_states.pop()
            return
        pattern = Word("")
        while self.pos < len(self.text):
            char = self.text[self.pos]
            if char == ")":
                self.pos += 1
                self.case_states[-1] = "body"
                self.events.extend(_wrap(pattern.nested))
                return
            if char == "'":
                self._single_quote(pattern)
            elif char == '"':
                self._double_quote(pattern)
            elif char == "`":
                self._backtick(pattern)
            elif char == "$":
                self._dollar(pattern)
            else:
                self.pos += 2 if char == "\\" else 1
        self.case_states.pop()  # no pattern left: the text ends inside the case

    # ---- redirections and here-docs ----------------------------------

    def _redirect(self) -> None:
        if (
            self.current is not None
            and not self.current.quoted
            and _FD_PREFIX.match(self.current.text)
        ):
            self.current = None  # the 2 of `2>file` belongs to the redirection
        self._end_word()
        start = self.pos
        self.pos += 1
        while self.pos < len(self.text) and self.text[self.pos] in "<>|&":
            self.pos += 1
        operator = self.text[start : self.pos]
        if operator in "<>" and self.text.startswith("(", self.pos):
            return  # <(...) and >(...): the parenthesis opens a subshell
        if operator == "<<":
            strip_tabs = self.text.startswith("-", self.pos)
            self.pos += 1 if strip_tabs else 0
            delimiter, quoted = self._heredoc_delimiter()
            self.heredocs.append((delimiter, strip_tabs, quoted))
            self.words.extend(
                [Word(operator, is_operator=True), Word(delimiter, quoted=True)]
            )
            return
        self.words.append(Word(operator, is_operator=True))

    def _heredoc_delimiter(self) -> Tuple[str, bool]:
        while self.pos < len(self.text) and self.text[self.pos] in " \t":
            self.pos += 1
        word = Word("")
        while self.pos < len(self.text) and self.text[self.pos] not in _WORD_END:
            char = self.text[self.pos]
            if char == "'":
                self._single_quote(word)
            elif char == '"':
                self._double_quote(word)
            elif char == "\\":
                if self.text[self.pos + 1 : self.pos + 2] == "\n":
                    break  # a line continuation after the delimiter
                word.text += self.text[self.pos + 1 : self.pos + 2]
                word.quoted = True
                self.pos += 2
            else:
                word.text += char
                self.pos += 1
        return word.text, word.quoted

    def _consume_heredocs(self) -> None:
        """Read the here-doc bodies that start on the line after their command."""
        pending, self.heredocs = self.heredocs, []
        for delimiter, strip_tabs, quoted in pending:
            body: List[str] = []
            while self.pos < len(self.text):
                end = self.text.find("\n", self.pos)
                end = len(self.text) if end < 0 else end
                line = self.text[self.pos : end]
                self.pos = min(end + 1, len(self.text))
                candidate = line.lstrip("\t") if strip_tabs else line
                if candidate == delimiter:
                    break
                tail = candidate[len(delimiter) :]
                if (
                    self.until_paren
                    and candidate.startswith(delimiter)
                    and tail.strip() == ")"
                ):
                    self.pos = end - len(
                        tail
                    )  # `EOF)` closes the here-doc and the $(...)
                    break
                body.append(line)
            if not quoted:  # an unquoted here-doc still runs its $(...) and backticks
                self.events.extend(_Lexer("\n".join(body)).scan_substitutions())

    def scan_substitutions(self) -> List[Event]:
        """Treat the text as data (a here-doc body, arithmetic): only substitutions in it are commands."""
        holder = Word("")
        while self.pos < len(self.text):
            char = self.text[self.pos]
            if char == "\\":
                self.pos += 2
            elif char == "`":
                self._data_backtick(holder)
            elif self.text.startswith("$(", self.pos):
                self._dollar(holder)
            else:
                self.pos += 1
        return _wrap(holder.nested)

    def _data_backtick(self, holder: Word) -> None:
        try:
            self._backtick(holder)
        except ParseError:
            self.pos += 1  # a lone backtick in prose is data

    def _skip_line(self) -> None:
        end = self.text.find("\n", self.pos)
        self.pos = len(self.text) if end < 0 else end


def _flatten(parsed: List[Event]) -> Iterator[Event]:
    for event in parsed:
        for word in event.words:
            if word.nested:
                yield Event(OPEN)
                yield from _flatten(word.nested)
                yield Event(CLOSE)
        yield event


def events(command: str) -> Iterator[Event]:
    """Yield open/close/command/function events in order.

    A command substitution is reported just before the command that holds it,
    wrapped in open/close like a subshell, since its `cd` does not leak either.
    """
    return _flatten(_Lexer(command).run())


def _skip_wrapper(name: str, rest: List[Word]) -> Optional[List[Word]]:
    """Drop a wrapper's own arguments; None when the wrapper runs nothing."""
    value_options, positionals = _WRAPPERS[name]
    index = 0
    while index < len(rest):
        word = rest[index]
        if name == "command" and word.text in ("-v", "-V"):
            return None  # `command -v x` looks x up; it does not run it
        if word.text.startswith("-") and not word.quoted:
            index += 2 if word.text in value_options else 1
        elif name == "env" and _ASSIGNMENT.match(word.text):
            index += 1
        elif positionals > 0:
            positionals -= 1
            index += 1
        else:
            break
    return rest[index:]


def simplify(words: List[Word]) -> Optional[Simple]:
    """Reduce a command's words to the program that runs, its arguments and redirects."""
    plain: List[Word] = []
    redirects: List[Tuple[str, str]] = []
    index = 0
    while index < len(words):
        if words[index].is_operator:
            target = words[index + 1].text if index + 1 < len(words) else ""
            redirects.append((words[index].text, target))
            index += 2
        else:
            plain.append(words[index])
            index += 1

    while plain:
        stripped = strip_leading(plain)
        name = os.path.basename(stripped[0].text) if stripped else ""
        if len(stripped) < len(plain):
            plain = stripped
        elif _ASSIGNMENT.match(plain[0].text):
            plain = plain[1:]
        elif name in _WRAPPERS:
            unwrapped = _skip_wrapper(name, plain[1:])
            if unwrapped is None:
                break
            plain = unwrapped
        else:
            break
    if not plain:
        return Simple("", [], redirects) if redirects else None
    return Simple(
        os.path.basename(plain[0].text), [w.text for w in plain[1:]], redirects
    )
