"""Layout-aware zone segmentation for Vietnamese administrative documents."""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass, field

from pdf_doc_manager.domain.enums import TextSource
from pdf_doc_manager.domain.models import BoundingBox, PageContent, PageTextBlock
from pdf_doc_manager.infrastructure.extraction.normalizer import (
    normalize_unicode_nfc,
    to_matching_upper,
)

_NOI_NHAN_RE = re.compile(r"^\s*N[OƠI]I\s+NH[AẬ]N\s*[:\.]?", re.IGNORECASE)
_HEADER_REPUBLIC_MARKER = "CONG HOA XA HOI CHU NGHIA VIET NAM"

_SIGNATURE_METADATA_PATTERNS = (
    "KY BOI:",
    "NGUOI KY:",
    "THOI GIAN KY:",
    "NGAY KY:",
    "CHU KY SO",
    "SIGNED BY",
    "DIGITALLY SIGNED",
    "SIGNATURE VALID",
    "CO QUAN KY:",
)

_INCOMING_STAMP_PATTERNS = (
    "CONG VAN DEN",
    "VAN BAN DEN",
    "SO DEN:",
    "DEN SO:",
    "NGAY DEN:",
    "CHUYEN:",
)

_BODY_CITATION_STOP_PREFIXES = (
    "CAN CU ",
    "THUC HIEN ",
    "THEO DE NGHI ",
    "XET DE NGHI ",
    "DIEU 1",
    "1. ",
)


def is_signature_metadata_line(ascii_upper: str) -> bool:
    """Return True if a line belongs to an embedded digital signature stamp/panel."""
    if not ascii_upper:
        return False
    if any(pat in ascii_upper for pat in _SIGNATURE_METADATA_PATTERNS):
        return True
    if ("THOI GIAN" in ascii_upper or "KY BOI" in ascii_upper) and re.search(
        r"\d{1,2}:\d{2}(?::\d{2})?", ascii_upper
    ):
        return True
    return False


def is_incoming_stamp_line(ascii_upper: str) -> bool:
    """Return True if a line belongs to an incoming document registration stamp ('Công văn đến')."""
    return bool(ascii_upper) and any(pat in ascii_upper for pat in _INCOMING_STAMP_PATTERNS)


@dataclass(slots=True)
class LineSpan:
    """Single text line with page origin, text source, confidence, and optional bbox."""

    page_number: int
    line_index: int
    text: str
    ascii_upper: str
    text_source: TextSource
    ocr_confidence: float | None = None
    bbox: BoundingBox | None = None
    blocks: list[PageTextBlock] = field(default_factory=list)
    page_width: float | None = None
    page_height: float | None = None


@dataclass(slots=True)
class DocumentLayout:
    """Segmented structural zones across a multi-page administrative document."""

    pages_count: int
    lines: list[LineSpan] = field(default_factory=list)
    header_lines: list[LineSpan] = field(default_factory=list)
    opening_body_lines: list[LineSpan] = field(default_factory=list)
    footer_lines: list[LineSpan] = field(default_factory=list)
    noi_nhan_global_index: int | None = None
    multi_document_count: int = 0
    page_sources: dict[int, TextSource] = field(default_factory=dict)
    page_blocks: dict[int, list[PageTextBlock]] = field(default_factory=dict)
    page_dimensions: dict[int, tuple[float, float]] = field(default_factory=dict)
    locked_header_lines: list[LineSpan] = field(default_factory=list)
    header_locked: bool = False

    def number_date_lines(self) -> list[LineSpan]:
        """Strict top-of-page-1 lines allowed for doc_number / issue_date extraction (v1.2.2 header lock)."""
        if self.header_locked:
            return self.locked_header_lines
        return self.header_lines or [ln for ln in self.lines if ln.page_number == 1][:16]


# Header lock: doc_number / issue_date are only read above the body markers and in the top 38% of page 1.
HEADER_LOCK_STOP_PREFIXES: tuple[str, ...] = (
    "KINH GUI",
    "CAN CU",
    "V/V",
    "VE VIEC",
    "TRICH YEU",
)
HEADER_LOCK_MAX_Y_FRACTION = 0.38
ISSUE_DATE_RIGHT_MIN_X_FRACTION = 0.45
ISSUE_DATE_TOP_MAX_Y_FRACTION = 0.38


def compute_locked_header_lines(header_lines: list[LineSpan]) -> list[LineSpan]:
    """Cut header lines at body markers (Căn cứ / Kính gửi / V/v / Về việc) and below 35% page height."""
    locked: list[LineSpan] = []
    for ln in header_lines:
        up = ln.ascii_upper
        if up.startswith(HEADER_LOCK_STOP_PREFIXES):
            break
        bb = ln.bbox
        if bb is not None:
            ph = bb.page_height or ln.page_height
            pw = bb.page_width or ln.page_width
            is_full_page = ph and ph > 0 and (not pw or pw <= 0 or ph >= 0.85 * pw)
            if is_full_page and (bb.y0 / ph) > HEADER_LOCK_MAX_Y_FRACTION:
                continue
        locked.append(ln)
    return locked


def merge_bboxes(
    boxes: list[BoundingBox],
    page_width: float | None = None,
    page_height: float | None = None,
) -> BoundingBox | None:
    """Merge non-empty BoundingBoxes on the same page into one tight enclosing box."""
    valid = [b for b in boxes if b is not None]
    if not valid:
        return None
    first = valid[0]
    return BoundingBox(
        x0=min(b.x0 for b in valid),
        y0=min(b.y0 for b in valid),
        x1=max(b.x1 for b in valid),
        y1=max(b.y1 for b in valid),
        page_width=first.page_width or page_width,
        page_height=first.page_height or page_height,
    )


def group_blocks_into_visual_lines(
    blocks: list[PageTextBlock],
    page_height: float | None = None,
) -> list[list[PageTextBlock]]:
    """Cluster word/line PageTextBlocks into top-to-bottom visual lines sorted left-to-right."""
    positioned = [b for b in blocks if b.bbox is not None and b.text and b.text.strip()]
    if not positioned:
        return []

    def _y_center(b: PageTextBlock) -> float:
        assert b.bbox is not None
        return (b.bbox.y0 + b.bbox.y1) / 2.0

    def _height(b: PageTextBlock) -> float:
        assert b.bbox is not None
        return max(1.0, abs(b.bbox.y1 - b.bbox.y0))

    ordered = sorted(positioned, key=lambda b: (_y_center(b), b.bbox.x0 if b.bbox else 0.0))
    lines: list[list[PageTextBlock]] = []
    line_centers: list[float] = []
    line_heights: list[float] = []

    max_abs_tol = (0.022 * page_height) if (page_height and page_height > 0) else 45.0

    for blk in ordered:
        yc = _y_center(blk)
        bh = _height(blk)
        if not lines:
            lines.append([blk])
            line_centers.append(yc)
            line_heights.append(bh)
            continue

        cur_center = line_centers[-1]
        cur_h = line_heights[-1]
        tol = min(max_abs_tol, max(10.0, 0.65 * max(cur_h, bh)))
        if abs(yc - cur_center) <= tol:
            lines[-1].append(blk)
            # Incremental mean center and median-like height update
            n = len(lines[-1])
            line_centers[-1] = ((cur_center * (n - 1)) + yc) / n
            heights_sorted = sorted(_height(item) for item in lines[-1])
            line_heights[-1] = heights_sorted[len(heights_sorted) // 2]
        else:
            lines.append([blk])
            line_centers.append(yc)
            line_heights.append(bh)

    for ln_blocks in lines:
        ln_blocks.sort(key=lambda b: (b.bbox.x0 if b.bbox else 0.0, b.bbox.y0 if b.bbox else 0.0))
    return lines


def split_visual_line_columns(
    line_blocks: list[PageTextBlock],
    page_width: float | None,
) -> list[list[PageTextBlock]]:
    """Split a sorted visual line into column segments when a wide horizontal gap appears."""
    if not line_blocks:
        return []
    ordered = sorted(
        (b for b in line_blocks if b.bbox is not None),
        key=lambda b: b.bbox.x0 if b.bbox else 0.0,
    )
    if not ordered:
        return [list(line_blocks)]
    pw = page_width or (ordered[0].bbox.page_width if ordered[0].bbox else None) or 0.0
    heights = sorted(
        max(1.0, abs(b.bbox.y1 - b.bbox.y0))
        for b in ordered
        if b.bbox is not None
    )
    med_h = heights[len(heights) // 2] if heights else 24.0
    gap_threshold = max(0.12 * pw, 4.5 * med_h) if pw > 0 else max(120.0, 4.5 * med_h)

    segments: list[list[PageTextBlock]] = [[ordered[0]]]
    prev_x1 = ordered[0].bbox.x1 if ordered[0].bbox else 0.0
    for blk in ordered[1:]:
        assert blk.bbox is not None
        if blk.bbox.x0 - prev_x1 >= gap_threshold:
            segments.append([blk])
        else:
            segments[-1].append(blk)
        prev_x1 = max(prev_x1, blk.bbox.x1)
    return segments


def _score_segment_match(
    target_tokens: list[str],
    target_norm: str,
    seg_blocks: list[PageTextBlock],
) -> tuple[float, list[PageTextBlock]]:
    """Score how closely a block segment matches `target_tokens` and return the tight matched slice."""
    block_norms = [to_matching_upper(b.text) for b in seg_blocks]
    seg_text = " ".join(t for t in block_norms if t)
    if not seg_text:
        return 0.0, []

    if len(target_norm) >= 4 and (seg_text == target_norm or target_norm in seg_text):
        # Tighten to blocks corresponding to target_tokens when the segment is longer (2-column merge)
        if len(target_tokens) >= 1 and len(seg_blocks) > len(target_tokens):
            best_win: tuple[float, list[PageTextBlock]] | None = None
            target_cnt = Counter(target_tokens)
            for i in range(len(seg_blocks)):
                win_cnt: Counter[str] = Counter()
                hits = 0
                chosen: list[PageTextBlock] = []
                for j in range(i, min(len(seg_blocks), i + len(target_tokens) + 3)):
                    btok = block_norms[j]
                    if not btok:
                        continue
                    chosen.append(seg_blocks[j])
                    sub_toks = btok.split()
                    for st in sub_toks:
                        if win_cnt[st] < target_cnt[st]:
                            win_cnt[st] += 1
                            hits += 1
                    if hits == len(target_tokens):
                        compactness = len(target_tokens) / max(1, len(chosen))
                        score = 1.0 + 0.1 * compactness
                        if best_win is None or score > best_win[0]:
                            best_win = (score, list(chosen))
                        break
            if best_win is not None:
                return best_win
        return 1.05, list(seg_blocks)

    target_cnt = Counter(target_tokens)
    seg_toks: list[tuple[int, str]] = []
    for idx, bnorm in enumerate(block_norms):
        for tok in bnorm.split():
            if tok:
                seg_toks.append((idx, tok))

    if not seg_toks:
        return 0.0, []

    matched_indices: list[int] = []
    used_counts: Counter[str] = Counter()
    exact_hits = 0
    for b_idx, tok in seg_toks:
        if used_counts[tok] < target_cnt[tok]:
            used_counts[tok] += 1
            exact_hits += 1
            matched_indices.append(b_idx)

    # Also allow substring token containment for merged punctuation/tokens
    if exact_hits == 0:
        for b_idx, tok in seg_toks:
            if any(
                (len(tt) >= 2 and (tt in tok or tok in tt))
                for tt in target_tokens
            ):
                matched_indices.append(b_idx)
                exact_hits += 1

    if not matched_indices:
        return 0.0, []

    coverage = exact_hits / max(1, len(target_tokens))
    precision = exact_hits / max(1, len(seg_toks))
    if coverage < 0.45 and exact_hits < 2:
        return 0.0, []

    lo = min(matched_indices)
    hi = max(matched_indices)
    tight_slice = seg_blocks[lo : hi + 1]
    score = 0.72 * coverage + 0.28 * precision
    return score, tight_slice


def _match_line_bbox_and_conf(
    line_text: str,
    page: PageContent,
    *,
    line_index: int = 0,
    total_lines: int = 1,
    visual_lines: list[list[PageTextBlock]] | None = None,
) -> tuple[BoundingBox | None, float | None, list[PageTextBlock]]:
    if not page.blocks or not line_text.strip():
        return None, page.ocr_confidence, []
    target_norm = to_matching_upper(line_text)
    if not target_norm:
        return None, page.ocr_confidence, []
    target_tokens = [t for t in target_norm.split() if t]
    if not target_tokens:
        return None, page.ocr_confidence, []

    vlines = (
        visual_lines
        if visual_lines is not None
        else group_blocks_into_visual_lines(page.blocks, page.page_height)
    )
    if not vlines:
        return None, page.ocr_confidence, []

    page_h = page.page_height or max(
        (b.bbox.page_height or b.bbox.y1 for b in page.blocks if b.bbox is not None),
        default=1.0,
    )
    expected_y_frac = (line_index + 0.5) / max(1, total_lines)

    best_score = 0.0
    best_blocks: list[PageTextBlock] = []
    for vline in vlines:
        # Evaluate both whole visual line (when 2-col text merged cleanly) and individual column segments
        candidates_to_score: list[list[PageTextBlock]] = [vline]
        cols = split_visual_line_columns(vline, page.page_width)
        if len(cols) > 1:
            candidates_to_score.extend(cols)

        vline_y = sum((b.bbox.y0 + b.bbox.y1) / 2.0 for b in vline if b.bbox) / max(1, len(vline))
        y_frac = vline_y / max(1.0, page_h)
        y_penalty = 0.15 * abs(expected_y_frac - y_frac)

        for cand_seg in candidates_to_score:
            raw_score, matched_slice = _score_segment_match(
                target_tokens, target_norm, cand_seg
            )
            if raw_score <= 0.0 or not matched_slice:
                continue
            final_score = raw_score - y_penalty
            if final_score > best_score:
                best_score = final_score
                best_blocks = matched_slice

    if not best_blocks:
        return None, page.ocr_confidence, []

    merged_bbox = merge_bboxes(
        [b.bbox for b in best_blocks if b.bbox is not None],
        page_width=page.page_width,
        page_height=page.page_height,
    )
    matched_confs = [b.confidence for b in best_blocks if b.confidence > 0]
    line_conf = (
        round(sum(matched_confs) / len(matched_confs), 4)
        if matched_confs and page.text_source == TextSource.OCR
        else page.ocr_confidence
    )
    return merged_bbox, line_conf, best_blocks


def analyze_document_layout(pages: list[PageContent]) -> DocumentLayout:
    """Segment pages into Header, Opening Body (excluding Nơi nhận), Footer, and detect multi-doc."""
    all_lines: list[LineSpan] = []
    page_sources: dict[int, TextSource] = {}
    page_blocks: dict[int, list[PageTextBlock]] = {}
    page_dimensions: dict[int, tuple[float, float]] = {}
    republic_pages: set[int] = set()
    republic_occurrences = 0

    for page in sorted(pages, key=lambda p: p.page_number):
        page_sources[page.page_number] = page.text_source
        if page.blocks:
            page_blocks[page.page_number] = list(page.blocks)
        if page.page_width and page.page_height:
            page_dimensions[page.page_number] = (float(page.page_width), float(page.page_height))
        elif page.blocks:
            first_bb = next((b.bbox for b in page.blocks if b.bbox is not None), None)
            if first_bb and first_bb.page_width and first_bb.page_height:
                page_dimensions[page.page_number] = (float(first_bb.page_width), float(first_bb.page_height))

        visual_lines = (
            group_blocks_into_visual_lines(page.blocks, page.page_height)
            if page.blocks
            else []
        )
        raw = normalize_unicode_nfc(page.raw_text or "")
        split_lines = [ln.strip() for ln in raw.splitlines() if ln.strip()]
        pw_dim, ph_dim = page_dimensions.get(page.page_number, (page.page_width or 0.0, page.page_height or 0.0))
        for idx, line_text in enumerate(split_lines):
            ascii_up = to_matching_upper(line_text)
            if _HEADER_REPUBLIC_MARKER in ascii_up:
                republic_pages.add(page.page_number)
                republic_occurrences += 1
            bbox, line_conf, matched_blocks = _match_line_bbox_and_conf(
                line_text,
                page,
                line_index=idx,
                total_lines=len(split_lines),
                visual_lines=visual_lines,
            )
            all_lines.append(
                LineSpan(
                    page_number=page.page_number,
                    line_index=idx,
                    text=line_text,
                    ascii_upper=ascii_up,
                    text_source=page.text_source,
                    ocr_confidence=line_conf,
                    bbox=bbox,
                    blocks=matched_blocks,
                    page_width=pw_dim or None,
                    page_height=ph_dim or None,
                )
            )

    # Locate "Nơi nhận:" near the end of the document (never treat opening lines as Nơi nhận)
    noi_nhan_idx: int | None = None
    if all_lines:
        search_start = max(0, len(all_lines) // 2)
        for g_idx in range(len(all_lines) - 1, search_start - 1, -1):
            if _NOI_NHAN_RE.match(all_lines[g_idx].ascii_upper):
                noi_nhan_idx = g_idx
                break

    # Header zone: page 1 opening header strictly before body citations, Nơi nhận, or signature metadata
    header_lines: list[LineSpan] = []
    for ln in all_lines:
        if ln.page_number != 1 or ln.line_index >= 18:
            continue
        up = ln.ascii_upper
        if is_signature_metadata_line(up) or _NOI_NHAN_RE.match(up):
            break
        if ln.line_index >= 4 and up.startswith(_BODY_CITATION_STOP_PREFIXES):
            break
        header_lines.append(ln)

    # Opening body zone: pages 1-2 strictly BEFORE Nơi nhận and excluding digital signature blocks
    opening_body_lines: list[LineSpan] = []
    for g_idx, ln in enumerate(all_lines):
        if noi_nhan_idx is not None and g_idx >= noi_nhan_idx:
            break
        if ln.page_number <= 2 and not is_signature_metadata_line(ln.ascii_upper):
            opening_body_lines.append(ln)

    # Footer zone: last 24 lines near the end of the document
    last_page = max((p.page_number for p in pages), default=1)
    footer_lines = [
        ln
        for ln in all_lines[max(0, len(all_lines) - 24) :]
        if ln.page_number >= max(1, last_page - 1)
    ]

    multi_doc_count = max(len(republic_pages), republic_occurrences)
    return DocumentLayout(
        pages_count=len(pages),
        lines=all_lines,
        header_lines=header_lines,
        opening_body_lines=opening_body_lines,
        footer_lines=footer_lines,
        noi_nhan_global_index=noi_nhan_idx,
        multi_document_count=multi_doc_count,
        page_sources=page_sources,
        page_blocks=page_blocks,
        page_dimensions=page_dimensions,
        locked_header_lines=compute_locked_header_lines(header_lines),
        header_locked=True,
    )
