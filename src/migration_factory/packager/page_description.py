from __future__ import annotations

import base64
import re
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor

VisionFn = Callable[[str, str, list[str]], str]

SYSTEM_PROMPT = (
    "You describe one rendered Power BI report page so another assistant, which cannot see images, can rebuild it "
    "faithfully as a Databricks AI/BI dashboard page. Be exact and factual; never guess values you cannot read."
)
USER_PROMPT = (
    "Describe this Power BI page. Use plain text, one block per visual, in reading order (top-left to bottom-right). "
    "Start with the page title text. For each visual give: its title and subtitle; the chart type (say pie vs donut, "
    "smooth vs straight line, horizontal vs vertical bars); its approximate position and size as a share of the page "
    "width; every value shown on cards and in data labels, exactly as displayed (e.g. $22M, -4%); the axis label format "
    "and the category labels as shown (e.g. Jan, Feb); legend entries with the colour of each series (approximate hex); "
    "label styles (e.g. 'value (percent)'); conditional colours (e.g. red/green) and data bars; whether blanks are shown "
    "as empty cells; totals rows. Skip visuals that only show an error message and say so."
)


def describe_page_images(page_images: list[bytes], vision: VisionFn, max_workers: int = 4) -> list[str]:
    """One text description per page image, in page order; a page the model fails on gets an explanatory line."""

    def _one(image: bytes) -> str:
        url = "data:image/png;base64," + base64.b64encode(image).decode("ascii")
        try:
            return vision(SYSTEM_PROMPT, USER_PROMPT, [url]).strip() or "(the vision model returned no description)"
        except Exception as exc:
            return f"(page not described: {str(exc)[:160]})"

    if not page_images:
        return []
    with ThreadPoolExecutor(max_workers=max(1, min(max_workers, len(page_images)))) as pool:
        return list(pool.map(_one, page_images))


def _norm(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", text.lower())


def match_descriptions_to_pages(descriptions: list[str], page_names: list[str]) -> list[tuple[str, str]]:
    if len(descriptions) == len(page_names):
        return list(zip(page_names, descriptions))
    remaining = list(range(len(descriptions)))
    paired: list[tuple[str, str]] = []
    for name in page_names:
        key = _norm(name)
        hit = next((i for i in remaining if key and key in _norm(descriptions[i].strip().splitlines()[0][:240] if descriptions[i].strip() else "")), None)
        if hit is not None:
            remaining.remove(hit)
            paired.append((name, descriptions[hit]))
    unnamed = [name for name in page_names if name not in {n for n, _ in paired}]
    for index in remaining:
        paired.append((unnamed.pop(0) if unnamed else f"Page {index + 1}", descriptions[index]))
    order = {name: i for i, name in enumerate(page_names)}
    return sorted(paired, key=lambda pair: order.get(pair[0], len(order)))


def page_descriptions_block(report_name: str, descriptions: list[str], page_names: list[str] | None = None) -> str:
    if not descriptions:
        return ""
    lines = [
        f"  - **{report_name}** — what each Power BI page looks like (described from the rendered page images, which you cannot open yourself):"
    ]
    for number, (name, text) in enumerate(match_descriptions_to_pages(descriptions, page_names or []), start=1):
        lines.append(f"      Page {number} '{name}':")
        lines.extend(f"        {line}" for line in text.splitlines() if line.strip())
    return "\n".join(lines)


def page_descriptions_reference(report_name: str, volume_path: str) -> str:
    return (
        f"  - **{report_name}** — before building it, read `{volume_path}`: it describes what each Power BI page looks like "
        "(card values, chart types, colours, labels, layout), taken from the rendered page images you cannot open yourself."
    )
