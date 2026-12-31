#!/usr/bin/env python3
"""Check a final reply for unfinished items before handing off a session."""
import sys

sys.dont_write_bytecode = True

import argparse
import json
import os
import re
import selectors
import stat
import unicodedata
from itertools import chain

LIMIT = 4 * 1024 * 1024
PHRASES = (
    "待确认", "待定", "回头再说", "回头再看", "稍后处理", "晚点再说", "剩余",
    "之后再说", "有待确认", "待跟进", "后续再", "TBD", "to be confirmed",
    "to be decided", "will confirm later", "follow up later", "remaining",
    "do it later", "later maybe", "check later", "revisit later", "we'll revisit",
    "we’ll revisit", "will revisit", "deal with … later",
)
CLASSES = ("dangling", "landed", "negated", "ignored_code", "ignored_quote")
CLAUSE = re.compile(r"[。！？；.!?;]")
# Keep English boundaries Unicode-aware while allowing adjacent Chinese prose.
LEFT = r"(?<![^\W\u3400-\u9fff])"
RIGHT = r"(?![^\W\u3400-\u9fff])"
NEGATION = re.compile(
    r"(?:没有|无|不存在|不再|没什么|没)[ \t]*(?:任何的?)?[ \t]*$"
    rf"|{LEFT}(?:no|not|nothing|none|without)[ \t]+(?:any[ \t]+)?$", re.I
)
NO_REMAINING = re.compile(
    rf"{LEFT}no[ \t]+(?:tasks?|items?|work|issues?|actions?|steps?|tickets?|questions?|problems?)[ \t]+$", re.I
)
COMPLETED = re.compile(r"\s*(?:they|we|i) (?:completed|finished) the $", re.I)
LANDING = re.compile(
    r"任务卡|已写入|已记录|落到|不做了?"
    rf"|{LEFT}(?:next_action|inbox|recorded in|tracked in|added to){RIGHT}", re.I
)
# A denial vetoes the whole clause, including a second, bare destination name.
DENIED = re.compile(
    r"(?:未|没|不|无)[^，,]{0,20}(?:任务卡|落到|写入|写进|记录|不做|inbox|next_action)"
    r"|(?:任务卡|inbox|next_action)\s*(?:尚未|还没|未|没有|不存在|为空|is empty|is missing)"
    rf"|{LEFT}(?:no|not|never|without|[a-z]+n['’]t)\s+(?:\w+\s+){{0,5}}"
    rf"(?:tracked|recorded|added|inbox|next_action){RIGHT}",
    re.I,
)
SECRET = re.compile(
    r"""(?<![a-z0-9])(?:(?:sk-|ghp_|github_pat_|AKIA)[a-z0-9._~+/=-]+"""
    r"""|bearer\s+(?:"[^"\r\n]*"|'[^'\r\n]*'|[a-z0-9._~+/=-]+))"""
    r"|-----(?:BEGIN|END) (?:[A-Z0-9]+ )*PRIVATE KEY-----", re.I | re.ASCII
)
FENCE = re.compile(r" {0,3}(`{3,}|~{3,})(.*)")


def mask(value):
    return SECRET.sub(lambda m: "*" * len(m[0]), value)


def visible(value):
    return "".join(ascii(c)[1:-1] if unicodedata.category(c) in ("Cc", "Cf") else c
                   for c in value)


def deliver(stream, message):
    if stream is None or stream.closed:
        raise OSError("output stream unavailable")
    # Write directly so a broken pipe cannot trigger another flush at shutdown.
    fd = stream.fileno()
    data = memoryview(message.encode("utf-8", "backslashreplace"))
    while data:
        try:
            written = os.write(fd, data)
        except BrokenPipeError:
            return
        except BlockingIOError:
            # A consumer may wait for us to exit before it starts reading.
            with selectors.DefaultSelector() as selector:
                selector.register(fd, selectors.EVENT_WRITE)
                if not selector.select(timeout=1):
                    raise TimeoutError("output stalled")
            continue
        if not written:
            raise OSError("output write made no progress")
        data = data[written:]


class PlainFormatter(argparse.HelpFormatter):
    def __init__(self, prog, **kwargs):
        if sys.version_info >= (3, 14):
            kwargs["color"] = False
        super().__init__(prog, **kwargs)


class Parser(argparse.ArgumentParser):
    def __init__(self, **kwargs):
        if sys.version_info >= (3, 14):
            kwargs["color"] = False
        super().__init__(formatter_class=PlainFormatter, **kwargs)

    def _print_message(self, message, file=None):
        if message:
            deliver(file, message)

    def error(self, message):
        message = mask(message)
        if self.json_mode:
            deliver(sys.stdout, json.dumps({"version": 1, "error": message, "exit_code": 2}) + "\n")
            self.exit(2)
        super().error(visible(message))


def arguments():
    parser = Parser(description=__doc__, allow_abbrev=False)
    parser.add_argument("files", nargs="*", help="UTF-8 files or - for stdin (4 MiB each)")
    parser.add_argument("--text", action="append", default=[], help="scan literal text (repeatable)")
    parser.add_argument("--phrase", action="append", default=[], help="add a literal phrase (repeatable)")
    parser.add_argument("--include-quotes", action="store_true", help="check Markdown blockquotes")
    parser.add_argument("--strict", action="store_true", help="exit 1 for dangling items (already default)")
    parser.add_argument("--json", action="store_true", help="emit a single JSON report")
    parser.add_argument("--lang", choices=("zh", "en"),
                        default="en" if os.getenv("SESSION_HOOKS_LANG") == "en" else "zh")
    argv = sys.argv[1:]
    end = argv.index("--") if "--" in argv else len(argv)
    parser.json_mode = "--json" in argv[:end]
    args = parser.parse_intermixed_args(argv[:end])
    args.files.extend(argv[end + 1:])
    if any(not p.strip() or p.splitlines() != [p] for p in args.phrase):
        parser.error("--phrase requires a nonempty single line")
    if not args.files and not args.text:
        if sys.stdin is None or sys.stdin.isatty():
            parser.error("provide a file, - or --text")
        args.files.append("-")
    if args.files.count("-") > 1:
        parser.error("stdin can only be read once")
    return parser, args


def read_input(name, literal=None):
    if literal is not None:
        data = literal.encode("utf-8")
    elif name == "-":
        if sys.stdin is None or sys.stdin.closed:
            raise ValueError("stdin unavailable")
        data = bytearray()
        while len(data) <= LIMIT:
            chunk = sys.stdin.buffer.read(min(65536, LIMIT + 1 - len(data)))
            if chunk is None:
                raise ValueError("stdin would block before EOF")
            if not chunk:
                break
            data.extend(chunk)
    else:
        if not stat.S_ISREG(os.stat(name).st_mode):
            raise ValueError("expected a regular file")
        with open(name, "rb") as stream:
            data = stream.read(LIMIT + 1)
    if len(data) > LIMIT:
        raise ValueError("input exceeds 4 MiB")
    return data.decode("utf-8-sig")


def is_han(c):
    return "\u3400" <= c <= "\u9fff"


def phrase_pattern(phrases):
    # Prefer the longest alternative, so "follow up later" counts once.
    def alternative(p):
        if p == "deal with … later":
            return LEFT + r"deal with [^。！？；.!?;`]{1,100}? later" + RIGHT
        left = LEFT if p[0].isalnum() and not is_han(p[0]) else ""
        right = RIGHT if p[-1].isalnum() and not is_han(p[-1]) else ""
        if p == "有待确认":  # In 没有待确认 the 有 belongs to the negation.
            left = "(?<!没)"
        return left + re.escape(p) + right

    ordered = sorted(phrases, key=len, reverse=True)
    return re.compile("|".join(map(alternative, ordered)), re.I)


def inline_spans(line):
    # Pair equal-length backtick runs. Unmatched delimiters leave prose visible.
    runs = re.compile(r"`+")
    last = {len(m[0]): m.start() for m in runs.finditer(line)}
    width = 0
    for run in runs.finditer(line):
        size = len(run[0])
        if not width:
            i = run.start()
            while i and line[i - 1] == "\\":
                i -= 1
            if (run.start() - i) % 2:
                continue
        if not width and run.start() < last[size]:
            width, start = size, run.start()
        elif width == size:
            yield start, run.end()
            width = 0


CONTAINER = re.compile(r" {0,3}(?:(>)[ ]?|(?:[-+*]|[0-9]{1,9}[.)]) {1,4}(?! ))")
QUOTE = re.compile(r" {0,3}> ?")


def markdown_lines(text, include_quotes):
    fence = ""
    containers = []
    for number, line in enumerate(text.splitlines(), 1):
        body = line.expandtabs(4)
        if fence:
            # Each list marker needs its continuation indent, each quote a new >.
            for width in containers:
                if width is None:
                    prefix = QUOTE.match(body)
                    if not prefix:
                        break
                    body = body[prefix.end():]
                elif body.strip() and not body.startswith(" " * width):
                    break
                else:
                    body = body[width:]
            else:
                closer = FENCE.fullmatch(body)
                if closer and closer[1].startswith(fence) and not closer[2].strip():
                    fence = ""
                yield number, line, "ignored_code"
                continue
            fence = ""  # Dedent or end of quote. Reconsider this line as prose.
            body = line.expandtabs(4)

        containers = []
        offset = 0
        while True:
            prefix = CONTAINER.match(body, offset)
            if not prefix:
                break
            containers.append(None if prefix[1] else len(prefix[0]))
            offset = prefix.end()
        body = body[offset:]
        ignored = None
        if None in containers and not include_quotes:
            ignored = "ignored_quote"
        else:
            opener = FENCE.match(body)
            if opener and not (opener[1][0] == "`" and "`" in opener[2]):
                fence = opener[1]
                ignored = "ignored_code"
        yield number, line, ignored


def scan(name, text, pattern, include_quotes):
    name = mask(name)
    for number, line, ignored in markdown_lines(text, include_quotes):
        matches = pattern.finditer(line)
        first = next(matches, None)
        if first is None:
            continue
        # Keep offsets stable. Code cannot supply evidence or join a negation.
        spans = list(inline_spans(line)) if not ignored else []
        parts = []
        start = 0
        for left, right in spans:
            parts.extend((line[start:left], "#" * (right - left)))
            start = right
        prose = "".join(parts) + line[start:]
        spans = iter(spans)
        span = next(spans, None)
        safe = mask(line)
        boundaries = (m.start() for m in CLAUSE.finditer(prose))
        end = -1
        for match in chain((first,), matches):
            pos = match.start()
            while span and span[1] <= pos:
                span = next(spans, None)
            if pos > end:
                while pos > end:
                    begin = end + 1
                    end = next(boundaries, len(line))
                clause = prose[begin:end]
                landed = LANDING.search(clause) and not DENIED.search(clause)
            prefix = prose[max(begin, pos - 80):pos]
            remaining = match[0].lower() == "remaining"
            if ignored:
                kind = ignored
            elif span and span[0] <= pos:
                kind = "ignored_code"
            elif remaining and pos - begin <= 80 and COMPLETED.fullmatch(prefix):
                continue
            elif NEGATION.search(prefix) or (remaining and NO_REMAINING.search(prefix)):
                kind = "negated"
            elif landed:
                kind = "landed"
            else:
                kind = "dangling"
            start = max(0, min(pos - 50, len(line) - 120))
            yield dict(input=name, line=number, phrase=mask(safe[pos:match.end()]),
                       classification=kind,
                       excerpt=safe[start:start + 120].strip())


def main():
    parser, args = arguments()
    sources = [(path, None) for path in args.files]
    sources.extend((f"<text:{i}>", value) for i, value in enumerate(args.text, 1))
    inputs = []
    for name, literal in sources:
        try:
            inputs.append((name, read_input(name, literal)))
        except UnicodeError:
            parser.error(f"{name}: invalid UTF-8")
        except (OSError, ValueError) as exc:
            parser.error(f"{name}: {exc}")

    phrases = list(dict.fromkeys((*PHRASES, *args.phrase)))
    pattern = phrase_pattern(phrases)
    counts = dict.fromkeys(CLASSES, 0)
    if args.json:
        # Stream findings so a dense reply cannot multiply memory use by its excerpt length.
        header = dict(version=1, inputs=[mask(name) for name, _ in inputs], phrases=list(map(mask, phrases)))
        deliver(sys.stdout, json.dumps(header, ensure_ascii=False)[:-1] + ', "findings": [')
        separator = ""
    for name, text in inputs:
        for item in scan(name, text, pattern, args.include_quotes):
            counts[item["classification"]] += 1
            if args.json:
                deliver(sys.stdout, separator + json.dumps(item, ensure_ascii=False))
                separator = ","
            else:
                for key in ("input", "phrase", "excerpt"):
                    item[key] = visible(item[key])
                deliver(sys.stdout, "{input}:{line} [{classification}] {phrase}  {excerpt}\n".format(**item))
    if args.json:
        deliver(sys.stdout, '], "summary": ' + json.dumps(counts) + "}\n")
    else:
        label = "Summary" if args.lang == "en" else "汇总"
        deliver(sys.stdout, label + "  " + "  ".join(f"{k}={v}" for k, v in counts.items()) + "\n")
        if counts["dangling"]:
            deliver(sys.stdout, "Return to step 2 and record a destination.\n" if args.lang == "en"
                    else "请回到第 2 步，给悬空事项补上落点。\n")
    return int(bool(counts["dangling"]))


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (OSError, ValueError) as exc:
        try:
            deliver(sys.stderr, "closeout: " + visible(mask(str(exc))) + "\n")
        except (OSError, ValueError):
            pass
        sys.exit(2)
