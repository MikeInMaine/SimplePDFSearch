"""
Search query language.

    acme invoice            both words (AND - words in a row are ANDed)
    invoice | receipt       either word (OR; the word OR in capitals works too)
    -void                   page must NOT contain it
    "boat supply"           exact phrase
    invoic*                 wildcard: * stands for any letters/digits
    acme (invoice | void)   parentheses group

OR binds tighter than AND, like web search engines:
    acme invoice | receipt  ==  acme AND (invoice OR receipt)

Matching is done per page. No GUI code here.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Optional, Union


class QueryError(ValueError):
    """The query can't be used (shown to the user as-is)."""


# --------------------------------------------------------------------------- #
# Syntax tree
# --------------------------------------------------------------------------- #

@dataclass
class Term:
    text: str                     # word(s) as typed, wildcards included
    phrase: bool = False          # came from "quotes"
    pattern: Optional[re.Pattern] = None


@dataclass
class Not:
    child: "Node"


@dataclass
class And:
    children: list = field(default_factory=list)


@dataclass
class Or:
    children: list = field(default_factory=list)


Node = Union[Term, Not, And, Or]


# --------------------------------------------------------------------------- #
# Tokenizer
# --------------------------------------------------------------------------- #

_TOKEN = re.compile(r'''
    \s*(?:
        (?P<lparen>\()
      | (?P<rparen>\))
      | (?P<bar>\|)
      | (?P<minus>-)(?=[^\s|)])          # a minus directly in front of something
      | "(?P<quoted>[^"]*)"?             # quoted phrase (closing quote optional)
      | (?P<word>[^\s()|"]+)
    )''', re.VERBOSE)


def _tokenize(text: str) -> list[tuple[str, str]]:
    tokens, position = [], 0
    text = text.strip()
    while position < len(text):
        match = _TOKEN.match(text, position)
        if not match or match.end() == position:
            position += 1               # skip anything unexpected
            continue
        position = match.end()
        kind = match.lastgroup
        value = match.group(kind) if kind else ""
        if kind == "word" and value == "OR":
            kind = "bar"
        if kind == "word" and value.startswith("-") and len(value) > 1:
            tokens.append(("minus", "-"))       # "-word" written inside a word token
            value = value[1:]
        if kind == "quoted":
            value = " ".join(value.split())
        if kind in ("word", "quoted") and not re.search(r"\w", value.replace("*", "")):
            continue                            # nothing searchable (lone "-", "*", "...")
        tokens.append((kind, value))
    return tokens


# --------------------------------------------------------------------------- #
# Parser:  query := and ;  and := or+ ;  or := unary ('|' unary)* ;
#          unary := '-'? primary ;  primary := word | phrase | '(' and ')'
# --------------------------------------------------------------------------- #

class _Parser:
    def __init__(self, tokens):
        self.tokens = tokens
        self.index = 0

    def peek(self) -> Optional[str]:
        return self.tokens[self.index][0] if self.index < len(self.tokens) else None

    def take(self):
        token = self.tokens[self.index]
        self.index += 1
        return token

    def parse_and(self, inside_parens: bool) -> Optional[Node]:
        children = []
        while True:
            kind = self.peek()
            if kind is None:
                break
            if kind == "rparen":
                if inside_parens:
                    break
                self.take()                       # stray ")" - ignore it
                continue
            if kind == "bar":
                self.take()                       # "|" with nothing before it - ignore
                continue
            node = self.parse_or()
            if node is not None:
                children.append(node)
        if not children:
            return None
        return children[0] if len(children) == 1 else And(children=children)

    def parse_or(self) -> Optional[Node]:
        first = self.parse_unary()
        options = [first] if first is not None else []
        while self.peek() == "bar":
            self.take()
            if self.peek() in (None, "rparen", "bar"):
                continue                          # dangling "|" - ignore
            nxt = self.parse_unary()
            if nxt is not None:
                options.append(nxt)
        if not options:
            return None
        return options[0] if len(options) == 1 else Or(children=options)

    def parse_unary(self) -> Optional[Node]:
        negate = False
        while self.peek() == "minus":
            self.take()
            negate = not negate
        node = self.parse_primary()
        if node is None:
            return None
        return Not(child=node) if negate else node

    def parse_primary(self) -> Optional[Node]:
        kind = self.peek()
        if kind is None:
            return None
        if kind == "lparen":
            self.take()
            node = self.parse_and(inside_parens=True)
            if self.peek() == "rparen":
                self.take()                       # a missing ")" is forgiven
            return node
        if kind == "word":
            return Term(text=self.take()[1])
        if kind == "quoted":
            return Term(text=self.take()[1], phrase=True)
        self.take()
        return None


def parse(text: str, whole_words: bool = True, match_case: bool = False) -> Node:
    tree = _Parser(_tokenize(text)).parse_and(inside_parens=False)
    if tree is None:
        raise QueryError("Type the word(s) to look for.")
    if not positive_terms(tree):
        raise QueryError("The search needs at least one word to look for, not only excluded words (-word).")
    _compile(node=tree, whole_words=whole_words, match_case=match_case)
    return tree


# --------------------------------------------------------------------------- #
# Compiling terms to regular expressions
# --------------------------------------------------------------------------- #

def term_regex(text: str, whole_words: bool) -> str:
    """Regex source for a word or phrase; * matches any run of letters/digits."""
    words = text.split()
    parts = []
    for word in words:
        pieces = [re.escape(piece) for piece in word.split("*")]
        parts.append(r"\w*".join(pieces))
    body = r"\s+".join(parts)
    if whole_words:
        body = rf"(?<!\w){body}(?!\w)"
    return body


def _compile(node: Node, whole_words: bool, match_case: bool) -> None:
    flags = 0 if match_case else re.IGNORECASE
    if isinstance(node, Term):
        node.pattern = re.compile(term_regex(text=node.text, whole_words=whole_words), flags)
    elif isinstance(node, Not):
        _compile(node=node.child, whole_words=whole_words, match_case=match_case)
    else:
        for child in node.children:
            _compile(node=child, whole_words=whole_words, match_case=match_case)


# --------------------------------------------------------------------------- #
# Evaluating against one page's text
# --------------------------------------------------------------------------- #

def evaluate(node: Node, text: str, matches: list) -> bool:
    """True when the page satisfies the query. Matches of wanted terms are added to `matches`."""
    if isinstance(node, Term):
        found = list(node.pattern.finditer(text))
        matches.extend(found)
        return bool(found)
    if isinstance(node, Not):
        return not evaluate(node=node.child, text=text, matches=[])   # excluded words aren't "hits"
    if isinstance(node, And):
        ok = True
        for child in node.children:
            ok = evaluate(node=child, text=text, matches=matches) and ok   # evaluate all, for hit counts
        return ok
    ok = False
    for child in node.children:     # Or
        ok = evaluate(node=child, text=text, matches=matches) or ok
    return ok


def positive_terms(node: Node, negated: bool = False) -> list[Term]:
    """Terms the user is looking for (not the excluded ones) - used for highlighting."""
    if isinstance(node, Term):
        return [] if negated else [node]
    if isinstance(node, Not):
        return positive_terms(node=node.child, negated=not negated)
    terms = []
    for child in node.children:
        terms.extend(positive_terms(node=child, negated=negated))
    return terms


def describe(node: Node, top: bool = True) -> str:
    """Plain-English reading of the query, for the log."""
    if isinstance(node, Term):
        return f'"{node.text}"' if node.phrase else node.text
    if isinstance(node, Not):
        return "NOT " + describe(node=node.child, top=False)
    joiner = " AND " if isinstance(node, And) else " OR "
    inner = joiner.join(describe(node=child, top=False) for child in node.children)
    return inner if top else f"({inner})"


HELP_TEXT = """Search syntax

  acme invoice            pages with both words
  invoice | receipt       either word  (OR also works)
  -void                   leave out pages with this word
  "boat supply"           exact phrase
  invoic*                 * = any letters: invoice, invoices, invoicing
  acme (invoice | bill)   parentheses group words

| is applied before AND:  acme invoice | bill  means
acme AND (invoice OR bill).  Use parentheses to be sure.

Words are matched on the same page.
Whole words only: "acme" won't match "Acmeville".
Match case: "Acme" won't match "ACME".
The log shows how your search was understood."""
