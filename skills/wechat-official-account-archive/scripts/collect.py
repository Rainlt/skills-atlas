#!/usr/bin/env python3
"""Collect a WeRSS title list, then fetch only explicitly selected articles."""
import argparse
from datetime import date, datetime
from html import escape
import json
import math
from pathlib import Path
import re
import time
from zipfile import ZIP_DEFLATED, ZipFile
from zoneinfo import ZoneInfo

RESTRICTED = {401, 403, 429, 499, -2010, -2012, -2014, -2041}
ACCOUNT_ID = re.compile(r'MP_WXS_\d{6,20}\Z')
OFFICIAL_URL = re.compile(r'https://mp\.weixin\.qq\.com/s[/\w?&=.%+#~-]*\Z', re.ASCII)


def write_json(path, data):
    temp = path.with_suffix('.tmp')
    temp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    temp.replace(path)


def parse_titles(fetch, parse, book_id, start, end, zone, max_pages, record):
    """Stop at the lower date boundary, not a fixed number of articles."""
    offset = 0
    seen = set()
    for _ in range(max_pages):
        articles, groups = parse(fetch(book_id, offset=offset))
        if not groups:
            return 'end_of_list' if record['pages'] else 'empty_unverified'
        ids = {article['aid'] for article in articles}
        if ids and ids <= seen:
            return 'repeated_page'
        dates = []
        for article in articles:
            stamp = article['update_time'] or article['create_time']
            if not stamp:
                record['undated'] += 1
                continue
            published = datetime.fromtimestamp(stamp, zone)
            dates.append(published.date())
            if start <= published.date() <= end and article['aid'] not in seen:
                record['articles'].append(dict(review_id=article['aid'], url=article['link'],
                                               title=article['title'], published=published.isoformat()))
                seen.add(article['aid'])
        record['pages'].append(dict(offset=offset, groups=groups, items=len(articles),
                                    oldest=min(dates).isoformat() if dates else None))
        if dates and min(dates) < start:
            return 'past_start'
        seen.update(ids)
        offset += groups
    return 'page_limit'


def valid_body(html):
    from bs4 import BeautifulSoup
    soup = BeautifulSoup(html, 'html.parser')
    for node in soup.select('script, style, form, #js_common_share_desc_wrap'):
        node.decompose()
    for node in soup.select('iframe, object, embed, link, meta, base, svg'):
        node.decompose()
    for tag in soup.find_all():
        for attr, value in list(tag.attrs.items()):
            if attr.startswith('on') or attr == 'srcdoc' or (attr in ('href', 'src') and str(value).strip().lower().startswith('javascript:')):
                del tag.attrs[attr]
    text = soup.get_text(' ', strip=True)
    if any(mark in text for mark in ('环境异常，请完成', '完成安全验证后', '访问过于频繁')):
        return 'access_stopped', None
    if text:
        return 'text', str(soup)
    if soup.find('img', src=True) or soup.find('img', attrs={'data-src': True}):
        return 'image_only', str(soup)
    return 'empty', None


def export_bodies(inputs, output):
    output.parent.mkdir(parents=True, exist_ok=True)
    index = []
    with ZipFile(output, 'x', ZIP_DEFLATED) as archive:
        seen = set()
        for source in inputs:
            for row in json.loads(source.read_text(encoding='utf-8')):
                if row.get('status') not in ('text', 'image_only') or row['review_id'] in seen:
                    continue
                seen.add(row['review_id'])
                name = f"articles/{len(index) + 1:04}.html"
                title = escape(row['title'])
                account = escape(row.get('account') or row['book_id'])
                link = row.get('url') or ''
                source_link = f'<a href="{escape(link, quote=True)}">微信原文</a>' if OFFICIAL_URL.fullmatch(link) else ''
                header = f'<h1>{title}</h1><p>{account} · {escape(row["published"])} · {source_link}</p>'
                archive.writestr(name, '<!doctype html><meta charset="utf-8">'
                                 '<meta name="viewport" content="width=device-width, initial-scale=1">'
                                 f'<title>{title}</title>{header}<article>{row["html"]}</article>')
                index.append(dict({key: value for key, value in row.items() if key != 'html'}, file=name))
        archive.writestr('index.json', json.dumps(index, ensure_ascii=False, indent=2) + '\n')
    print(f'Exported {len(index)} articles')
    return 0 if index else 2


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_subparsers(dest='action', required=True)
    for action in ('list', 'body'):
        mode = actions.add_parser(action)
        mode.add_argument('input', type=Path)
        mode.add_argument('output', type=Path, help='New result JSON; use a separate path per run.')
        mode.add_argument('--from-date', required=True, type=date.fromisoformat)
        mode.add_argument('--through-date', required=True, type=date.fromisoformat)
        mode.add_argument('--timezone', default='Asia/Shanghai')
        mode.add_argument('--interval', type=float, default=6)
        mode.add_argument('--max-pages', type=int, default=20)
    export = actions.add_parser('export', help='Build a ZIP from one or more body result JSON files.')
    export.add_argument('output', type=Path)
    export.add_argument('inputs', nargs='+', type=Path)
    args = parser.parse_args()
    if args.output.exists():
        parser.error('Choose a new output file to preserve previous results.')
    if args.action == 'export':
        return export_bodies(args.inputs, args.output)
    if args.from_date > args.through_date or not math.isfinite(args.interval) or args.interval < 1 or args.max_pages < 1:
        parser.error('Check the date range, request interval and page limit.')
    zone = ZoneInfo(args.timezone)
    entries = json.loads(args.input.read_text(encoding='utf-8'))
    if not isinstance(entries, list) or not entries:
        parser.error('Input must be a nonempty JSON array.')
    for entry in entries:
        if not ACCOUNT_ID.fullmatch(entry['book_id']):
            parser.error('Every entry needs a valid MP_WXS_ Book ID.')
        if args.action == 'list' and (not entry.get('names') or not all(isinstance(name, str) and name.strip() for name in entry['names'])):
            parser.error('Provide at least one expected account name for each Book ID.')
        if args.action == 'body' and (not re.fullmatch(re.escape(entry['book_id']) + r'_[\w~.=\-]+', entry['review_id']) or not args.from_date <= datetime.fromisoformat(entry['published']).astimezone(zone).date() <= args.through_date):
            parser.error('Body inputs must belong to their Book ID and the requested date range.')
    if not Path('data/wx.lic').is_file():
        parser.error('Run from the authorized WeRSS instance directory.')
    # Import only for network runs. The collection logic can be tested without a session.
    from core.wx.model.weread_mp import MpsWereadMP, WereadMPAPIError, build_mp_link_from_review_id, parse_mp_articles
    provider = MpsWereadMP()
    provider._load_weread_auth()
    if len(provider._weread_accounts) != 1 or not provider._weread_cookies:
        parser.error('Use a single account authorized through the WeRSS interface.')

    def paced(call, *values, **kw):
        time.sleep(args.interval)
        return call(*values, **kw)

    args.output.parent.mkdir(parents=True, exist_ok=True)
    records = []
    for entry in entries:
        # Only emit fields the report needs. Do not echo arbitrary input fields or upstream error text.
        data = {'book_id': entry['book_id']}
        record = dict(data)
        records.append(record)
        try:
            if args.action == 'list':
                record.update(pages=[], articles=[], undated=0)
                cover = paced(provider._get_mp_cover, entry['book_id'])
                record['account'] = (cover.get('name') or '').strip()
                if record['account'] not in entry['names']:
                    record['status'] = 'identity_mismatch'
                else:
                    record['status'] = parse_titles(
                        lambda *a, **kw: paced(provider._get_mp_articles_page, *a, **kw),
                        parse_mp_articles, entry['book_id'], args.from_date, args.through_date,
                        zone, args.max_pages, record,
                    )
                    for article in record['articles']:
                        article.update(book_id=entry['book_id'], account=record['account'])
                        if not article['url']:
                            article['url'] = build_mp_link_from_review_id(article['review_id'], entry['book_id'])
            else:
                for key in ('review_id', 'url', 'title', 'published'):
                    record[key] = entry[key]
                record['account'] = entry.get('account')
                status, html = valid_body(paced(provider._get_mp_content, entry['review_id']))
                record.update(status=status, html=html)
        except WereadMPAPIError as exc:
            code = exc.code
            restricted = str(code) in {str(value) for value in RESTRICTED}
            record.update(status='access_stopped' if restricted else 'request_failed', code=code)
        write_json(args.output, records)
        print(record['book_id'], record['status'], flush=True)
        if record['status'] == 'access_stopped':
            return 2
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
