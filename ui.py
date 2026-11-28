"""Telegram HTML card layouts and live progress rendering."""

from __future__ import annotations

from html import escape

STAGES: list[tuple[str, str]] = [
    ("inbox", "inbox created"),
    ("code_sent", "code requested"),
    ("code", "code received"),
    ("signin", "signed in"),
    ("import", "import registered"),
    ("upload", "audio uploaded"),
    ("transcribe", "transcribing"),
    ("done", "first import finished"),
]

STAGE_PERCENT = [8, 20, 32, 46, 58, 72, 88, 100]

_TOP = "┏━━━━━━━━━━━━━━━━━━━━━━━━━━━━━┓"
_MID = "┣━━━━━━━━━━━━━━━━━━━━━━━━━━━━━┫"
_BOT = "┗━━━━━━━━━━━━━━━━━━━━━━━━━━━━━┛"
_SEP = " ─────────────────────────────────"


def esc(value: object) -> str:
    return escape(str(value), quote=False)


def bold(value: object) -> str:
    return f"<b>{esc(value)}</b>"


def code(value: object) -> str:
    return f"<code>{esc(value)}</code>"


def italic(value: object) -> str:
    return f"<i>{esc(value)}</i>"


def bar(percent: int, width: int = 18) -> str:
    percent = max(0, min(100, percent))
    filled = round(width * percent / 100)
    return "█" * filled + "░" * (width - filled)


def stage_from_text(text: str) -> int:
    lowered = text.lower()
    if "invite opened" in lowered or "inbox" in lowered:
        return 0
    if "code requested" in lowered:
        return 1
    if "code received" in lowered:
        return 2
    if "signed in" in lowered:
        return 3
    if "import registered" in lowered:
        return 4
    if "audio uploaded" in lowered:
        return 5
    if "transcrib" in lowered or "import stage" in lowered:
        return 6
    if "finished" in lowered:
        return 7
    return 0


def _header(title: str, index: int | None = None, total: int | None = None) -> str:
    if index is None:
        return f"{_TOP}\n┃  {bold(title)}\n{_MID}"
    label = f"ACCOUNT {index:02d}/{total:02d} · {title}"
    return f"{_TOP}\n┃  {bold(label)}\n{_MID}"


def welcome(link: str, counts: dict[str, int], workers: int, running: bool) -> str:
    imported = counts.get("imported", 0)
    failed = counts.get("failed", 0)
    signed = counts.get("signed_up", 0)
    lines = [
        _header("EDDIE REFERRAL CREATOR"),
        f"┃  {italic('parallel account builder · temp mail · referral import')}",
        _MID,
        f"┃  link      {code(link or 'not set')}",
        f"┃  workers   {code(workers)} concurrent",
        f"┃  queue     {code('running' if running else 'idle')}",
        _MID,
        f"┃  imported  {bold(imported)} / 10",
        f"┃  signed    {bold(signed)}",
        f"┃  failed    {bold(failed)}",
        f"┃  capacity  {code(bar(imported * 10, 18))}",
        _BOT,
        f"┃  {code('/run 3')} start · {code('/status')} stats · {code('/help')} commands",
        _BOT,
    ]
    return "\n".join(lines)


def help_card(workers: int) -> str:
    rows = [
        ("commands", ""),
        ("/setlink", "save referral link"),
        ("/link", "show active link"),
        ("/run n", f"create n accounts, {workers} at a time"),
        ("/status", "local counters"),
        ("/accounts", "last 10 accounts"),
        ("/stop", "cancel active batch"),
        ("/help", "this card"),
    ]
    lines = [_header("COMMAND REFERENCE")]
    for command, description in rows:
        if not description:
            lines.append(f"┃  {bold(command)}")
            continue
        lines.append(f"┃  {code(command.ljust(12))} {esc(description)}")
    lines.append(_BOT)
    lines.append(f"┃  {italic('buttons below work the same as commands')}")
    lines.append(_BOT)
    return "\n".join(lines)


def link_card(link: str, saved: bool = True) -> str:
    verb = "saved" if saved else "active"
    return "\n".join(
        [
            _header(f"REFERRAL LINK {verb.upper()}"),
            f"┃  {code(link)}",
            _BOT,
            f"┃  {italic('grab yours at app.heyeddie.ai/refer')}",
            _BOT,
        ]
    )


def error_card(title: str, message: str) -> str:
    return "\n".join(
        [
            f"{_TOP}\n┃  {bold(title)}\n{_MID}",
            f"┃  {esc(message)}",
            _BOT,
        ]
    )


def pool_card(ready: int, needed: int, last_email: str) -> str:
    percent = round(ready * 100 / needed) if needed else 100
    lines = [_header("PREPARING INBOXES")]
    lines.append(f"┃  {code(bar(percent))} {bold(f'{percent}%')}")
    lines.append(f"┃  ready    {bold(ready)} / {needed}")
    lines.append(f"┃  latest   {code(last_email or 'waiting…')}")
    lines.append(_MID)
    lines.append(f"┃  {italic('mail.tm issues one inbox per minute')}")
    lines.append(f"┃  {italic('workers launch together when ready')}")
    lines.append(_BOT)
    return "\n".join(lines)


def started_card(count: int, workers: int) -> str:
    return "\n".join(
        [
            _header("BATCH STARTED"),
            f"┃  queued    {bold(count)} accounts",
            f"┃  parallel  {bold(workers)} at once",
            f"┃  mode      {code('live cards below')}",
            _BOT,
            f"┃  {italic('each account gets its own updating panel')}",
            _BOT,
        ]
    )


def stopped_card() -> str:
    return _header("STOP SIGNAL SENT") + "\n┃  workers finish at the next checkpoint\n" + _BOT


def finished_card(done: int, failed: int) -> str:
    return "\n".join(
        [
            _header("BATCH FINISHED"),
            f"┃  completed {bold(done)}",
            f"┃  failed    {bold(failed)}",
            _BOT,
        ]
    )


def status_card(counts: dict[str, int], running: bool, workers: int) -> str:
    total = sum(counts.values()) or 1
    lines = [_header("LOCAL STATUS")]
    for status in ("imported", "signed_up", "failed"):
        number = counts.get(status, 0)
        lines.append(
            f"┃  {code(status.ljust(10))} {bold(number)}  {code(bar(round(number * 100 / total), 14))}"
        )
    lines.append(_MID)
    lines.append(f"┃  queue  {code('running' if running else 'idle')}")
    lines.append(f"┃  lanes  {code(workers)}")
    lines.append(_BOT)
    return "\n".join(lines)


def accounts_card(rows: list[dict[str, object]]) -> str:
    lines = [_header("RECENT ACCOUNTS")]
    if not rows:
        lines.append("┃  no records yet")
    for row in rows:
        status = str(row.get("status", "")).upper()
        email = str(row.get("email", ""))
        share = str(row.get("share_id") or "")
        row_id = int(row.get("id", 0))
        lines.append(f"┃  {code(f'#{row_id:02d}'.ljust(5))} {bold(status)}")
        lines.append(f"┃     {code(email[:38])}")
        if share:
            lines.append(f"┃     {code(share[:30])}")
        lines.append("┃  " + _SEP[2:])
    lines.append(_BOT)
    return "\n".join(lines)


def progress_card(
    index: int,
    total: int,
    email: str,
    link_label: str,
    stage: int,
    detail: str,
    status: str = "working",
) -> str:
    stage = max(0, min(len(STAGES) - 1, stage))
    percent = STAGE_PERCENT[stage]
    lines = [_header("IN PROGRESS", index, total)]
    lines.append(f"┃  inbox  {code(email)}")
    lines.append(f"┃  link   {code(link_label)}")
    lines.append(f"┃  bar    {code(bar(percent))} {bold(f'{percent}%')}")
    for position, (_, label) in enumerate(STAGES):
        if position < stage:
            marker = "[x]"
        elif position == stage:
            marker = "[>]"
        else:
            marker = "[ ]"
        lines.append(f"┃  {code(marker)} {esc(label)}")
    lines.append(f"┃  now    {code(detail[:44])}")
    lines.append(f"┃  state  {bold(status)}")
    lines.append(_BOT)
    return "\n".join(lines)


def result_card(
    index: int,
    total: int,
    email: str,
    link_label: str,
    ok: bool,
    detail: str,
    share_id: str = "",
) -> str:
    title = "DONE" if ok else "FAILED"
    lines = [_header(title, index, total)]
    lines.append(f"┃  inbox  {code(email)}")
    lines.append(f"┃  link   {code(link_label)}")
    lines.append(f"┃  bar    {code(bar(100 if ok else STAGE_PERCENT[4]))} {bold('100%' if ok else 'halted')}")
    for _, label in STAGES:
        lines.append(f"┃  {code('[x]' if ok else '[ ]')} {esc(label)}")
    if share_id:
        lines.append(f"┃  proj   {code(share_id)}")
    lines.append(f"┃  note   {code(detail[:120])}")
    lines.append(_BOT)
    return "\n".join(lines)
