"""Cache-only Argos menu. A single level of submenus works across Shell versions."""
import html
import shlex
import time
from datetime import timedelta

from .report import AGENT_NAMES, name, pct


def compact(n):
    for unit, suffix in ((10**12, 'T'), (10**9, 'B'), (10**6, 'M'), (1000, 'k')):
        if n >= unit or (n >= 1000 and n >= unit * 0.99995):
            return f'{n / unit:.1f}{suffix}'
    return str(int(n))


def escape(value):
    """The first pipe starts attributes. Every line is parsed separately."""
    text = ''.join(ch if ch.isprintable() else ' ' for ch in str(value)).replace('|', '/')
    return html.escape(text, quote=False)


def _action(executable, *args):
    # Argos parses the attribute with GLib.shell_parse_argv, then invokes
    # bash -c on its value. Quote independently at both boundaries.
    command = shlex.join([executable, *args])
    if '\n' in command or '\r' in command:
        return ''
    return f'bash={shlex.quote(command)} terminal=false'


def _agent_row(executable, agent, tokens, total, days):
    title = name(agent)[:18]
    percent = pct(tokens, total)
    value = compact(tokens)
    attrs = 'unescape=false emojize=false ansi=false'
    if agent in AGENT_NAMES:
        attrs += f' iconName=tokenlens-{agent} ' + _action(
            executable, 'dashboard', '--days', str(days), '--agent', agent)
    return (f'<span font_family="monospace">{escape(title.ljust(9))}'
            f' <b>{value:>7}</b>  <span alpha="75%">{escape(percent.rjust(6))}</span></span> | {attrs}')


def _timestamp(ts, now):
    if ts is None:
        return 'Never scanned'
    if now - ts < 60:
        return 'Updated just now'
    if now - ts < 3600:
        return f'Updated {int((now - ts) / 60)} min ago'
    local = time.localtime(ts)
    return time.strftime(f'Last scan %b {local.tm_mday}, %H:%M', local)


def render(cache, executable, today, now, states, last_scan, stale, burn_start, burn_end):
    """Only query aggregates needed in the dropdown. No full-history reports."""
    day = today.isoformat()
    agents = cache.agent_window_totals(day, day)
    total = sum(r[2] for r in agents)
    sessions = sum(r[1] for r in agents)
    last60 = cache.minute_total(burn_start, burn_end)
    failed = {a for a, _, s, _ in states if s == 'missing' or s.startswith('scan ')}
    new = {a for a, _, s, _ in states if s == 'never scanned'}
    overdue = {a for a, _, s, _ in states if s == 'stale'}
    status_icon = 'dialog-warning-symbolic' if stale or new else 'tokenlens-symbolic'
    result = [f'{compact(total)} | iconName={status_icon}', '---']
    if last_scan is None:
        result.append('<b>TokenLens</b>')
        result.append('Scan to load local usage' if states else 'No local usage sources found')
    else:
        result.append(f'<span size="x-large" weight="bold">{total:,}</span>  tokens today')
        result.append(f'<b>{compact(last60)}</b> last 60 min   ·   {sessions:,} session'
                      + ('' if sessions == 1 else 's'))
        if failed:
            result.append('Scan incomplete · ' + ', '.join(escape(name(a)) for a in sorted(failed)))
        elif new:
            result.append('Ready to scan · ' + ', '.join(escape(name(a)) for a in sorted(new)))
        elif overdue:
            result.append('Scan overdue · ' + ', '.join(escape(name(a)) for a in sorted(overdue)))
        elif stale:
            result.append('Usage may be out of date')
        else:
            yesterday = (today - timedelta(days=1)).isoformat()
            prev = cache.minute_total(yesterday + 'T00:00', yesterday + burn_end[10:])
            if prev:
                change = (total / prev - 1) * 100
                result.append(f'<small>{change:+,.1f}% vs yesterday at {burn_end[11:]}</small>')
        if agents:
            result.append('---')
            for agent, _, tokens, _ in agents:
                result.append(_agent_row(executable, agent, tokens, total, 1))
        ranges = []
        for days, rows in cache.recent_agent_totals(today).items():
            amount = sum(tokens for _, tokens in rows)
            if not amount:
                continue
            ranges.append(f'Last {days} days    <b>{compact(amount)}</b>')
            for agent, tokens in rows:
                ranges.append('--' + _agent_row(executable, agent, tokens, amount, days))
            command = _action(executable, 'dashboard', '--days', str(days))
            ranges.append(f'--View {days}-day chart | iconName=x-office-calendar-symbolic {command}')
        if ranges:
            result.extend(['---', *ranges])
    updated = '' if failed or overdue or new else f'   <small>{_timestamp(last_scan, now)}</small>'
    result.extend(['---',
                   'Open dashboard | iconName=window-new-symbolic ' + _action(executable, 'dashboard'),
                   f'Scan now{updated} | iconName=view-refresh-symbolic '
                   + _action(executable, 'scan', '--quiet') + ' refresh=true'])
    return '\n'.join(result)
