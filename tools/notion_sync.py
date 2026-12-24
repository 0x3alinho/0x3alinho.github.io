#!/usr/bin/env python3
"""Publish Ready/Published Notion posts into Jekyll _posts without deleting files."""
import datetime as dt
import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request

API = "https://api.notion.com/v1"
VERSION = "2025-09-03"
TOKEN = os.environ["NOTION_TOKEN"]
DATA_SOURCE_ID = os.environ["NOTION_DATA_SOURCE_ID"]

def api(method, path, payload=None):
    data = None if payload is None else json.dumps(payload).encode()
    req = urllib.request.Request(API + path, data=data, method=method, headers={
        "Authorization": "Bearer " + TOKEN,
        "Notion-Version": VERSION,
        "Content-Type": "application/json",
    })
    try:
        with urllib.request.urlopen(req, timeout=30) as response:
            return json.loads(response.read().decode())
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode(errors="replace")
        raise RuntimeError(f"Notion API {exc.code} on {path}: {detail}") from exc

def rich_text(items):
    out = []
    for item in items or []:
        value = item.get("plain_text") or item.get("text", {}).get("content", "")
        ann = item.get("annotations") or {}
        if item.get("href"): value = f"[{value}]({item['href']})"
        if ann.get("code"): value = chr(96) + value + chr(96)
        if ann.get("bold"): value = f"**{value}**"
        if ann.get("italic"): value = f"*{value}*"
        if ann.get("strikethrough"): value = f"~~{value}~~"
        out.append(value)
    return "".join(out)

def children(block_id):
    results, cursor = [], None
    while True:
        query = "?page_size=100"
        if cursor: query += "&start_cursor=" + urllib.parse.quote(cursor)
        page = api("GET", f"/blocks/{block_id}/children{query}")
        results.extend(page.get("results", []))
        if not page.get("has_more"): return results
        cursor = page.get("next_cursor")

def render_blocks(blocks, depth=0):
    lines = []
    for block in blocks:
        kind = block.get("type", "")
        value = block.get(kind, {})
        text = rich_text(value.get("rich_text", []))
        prefix = "  " * depth
        if kind == "paragraph":
            if text: lines.append(prefix + text)
        elif kind in ("heading_1", "heading_2", "heading_3"):
            lines.append("#" * int(kind[-1]) + " " + text)
        elif kind == "bulleted_list_item": lines.append(prefix + "- " + text)
        elif kind == "numbered_list_item": lines.append(prefix + "1. " + text)
        elif kind == "to_do":
            lines.append(prefix + ("- [x] " if value.get("checked") else "- [ ] ") + text)
        elif kind == "quote": lines.extend(["> " + line for line in text.splitlines() or [">"]])
        elif kind == "callout": lines.append("> " + text)
        elif kind == "code":
            fence = chr(96) * 3
            lines.extend([fence + value.get("language", ""), rich_text(value.get("rich_text", [])), fence])
        elif kind == "divider": lines.append("---")
        elif kind == "bookmark":
            url = value.get("url", "")
            if url: lines.append(f"[{url}]({url})")
        elif kind == "equation": lines.append("$$" + value.get("expression", "") + "$$")
        elif kind == "image":
            external = value.get("external", {}).get("url")
            if external: lines.append(f"![image]({external})")
        if block.get("has_children"):
            nested = render_blocks(children(block["id"]), depth + (1 if kind in ("bulleted_list_item", "numbered_list_item", "to_do") else 0))
            if nested: lines.extend(nested)
        if lines and lines[-1] != "": lines.append("")
    return lines

def prop_text(properties, name):
    prop = properties.get(name, {})
    if prop.get("type") == "title": return rich_text(prop.get("title", []))
    if prop.get("type") == "rich_text": return rich_text(prop.get("rich_text", []))
    return ""

def prop_select(properties, name):
    prop = properties.get(name, {})
    kind = prop.get("type")
    if kind in ("select", "status"): return (prop.get(kind) or {}).get("name", "")
    return ""

def prop_tags(properties, name):
    return [item["name"] for item in properties.get(name, {}).get("multi_select", [])]

def yaml_quote(value):
    return json.dumps(str(value), ensure_ascii=False)

def publish_date(page, properties):
    raw = (properties.get("Publish Date", {}).get("date") or {}).get("start") or page.get("created_time", "")
    if not raw: return dt.datetime.now(dt.timezone.utc)
    parsed = dt.datetime.fromisoformat(raw.replace("Z", "+00:00"))
    if parsed.tzinfo is None: parsed = parsed.replace(tzinfo=dt.timezone.utc)
    return parsed.astimezone(dt.timezone.utc)

def slugify(value):
    value = re.sub(r"[^a-z0-9]+", "-", value.lower().strip())
    return value.strip("-") or "notion-post"

def main():
    os.makedirs("_posts", exist_ok=True)
    pages, cursor = [], None
    while True:
        body = {"page_size": 100}
        if cursor: body["start_cursor"] = cursor
        result = api("POST", f"/data_sources/{DATA_SOURCE_ID}/query", body)
        pages.extend(result.get("results", []))
        if not result.get("has_more"): break
        cursor = result.get("next_cursor")

    exported = 0
    for page in pages:
        properties = page.get("properties", {})
        if prop_select(properties, "Status") not in ("Ready", "Published"): continue
        title = prop_text(properties, "Title").strip()
        if not title:
            print(f"Skipping {page.get('id')}: missing Title")
            continue
        date = publish_date(page, properties)
        slug = slugify(prop_text(properties, "Slug").strip() or title)
        suffix = page["id"].replace("-", "")[:12]
        created = dt.datetime.fromisoformat(page["created_time"].replace("Z", "+00:00"))
        path = os.path.join("_posts", f"{created:%Y-%m-%d}-notion-{suffix}.md")
        front = [
            "---",
            f"title: {yaml_quote(title)}",
            f"date: {date:%Y-%m-%d %H:%M:%S} +0000",
            f"permalink: {yaml_quote('/posts/' + slug + '/')}",
        ]
        category = prop_select(properties, "Category")
        tags = prop_tags(properties, "Tags")
        if category: front.append("categories: [" + yaml_quote(category) + "]")
        if tags: front.append("tags: [" + ", ".join(yaml_quote(tag) for tag in tags) + "]")
        front.append("---")
        body_text = "\n".join(render_blocks(children(page["id"]))).strip()
        with open(path, "w", encoding="utf-8") as output:
            output.write("\n".join(front) + "\n\n" + body_text + "\n")
        print(f"Synced: {path}")
        exported += 1
    print(f"Done. Synced {exported} post(s). No files were deleted.")

if __name__ == "__main__":
    try: main()
    except Exception as error:
        print(f"ERROR: {error}", file=sys.stderr)
        sys.exit(1)
