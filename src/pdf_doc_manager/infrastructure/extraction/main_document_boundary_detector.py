"""Detector for separating the first main administrative document from appendices, attachments, drawings, and trailing documents."""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from pdf_doc_manager.domain.enums import TextSource
from pdf_doc_manager.domain.models import MainDocumentBoundary, PageContent
from pdf_doc_manager.infrastructure.extraction.normalizer import (
    normalize_unicode_nfc,
    to_matching_upper,
)

# --- Closing / signature clues (checked primarily near page footer) ---
_NOI_NHAN_RE = re.compile(r"^\s*N[OƠI]I\s+NH[AẬ]N\s*[:\.]?", re.IGNORECASE)
_LUU_OR_NHU_TREN_RE = re.compile(
    r"^\s*(?:[-•*]\s*)?(?:NHU\s+TREN|LUU\s*[:\.]?\s*(?:VT|HS|VP))",
    re.IGNORECASE,
)
_SIGNER_TITLE_RE = re.compile(
    r"^\s*(?:KT\.|TL\.|TUQ\.|TM\.|Q\.)?\s*"
    r"(?:BO\s+TRUONG|THU\s+TRUONG|CHU\s+TICH|PHO\s+CHU\s+TICH|GIAM\s+DOC|PHO\s+GIAM\s+DOC|"
    r"CUC\s+TRUONG|PHO\s+CUC\s+TRUONG|TONG\s+GIAM\s+DOC|TRUONG\s+BAN|PHO\s+TRUONG\s+BAN|"
    r"CHANH\s+VAN\s+PHONG)\b",
    re.IGNORECASE,
)
_STAMP_OR_SIG_NOTE_RE = re.compile(
    r"(?:\(\s*(?:DA\s+KY|KY(?:\s*,?\s*GHI\s+RO\s+HO\s+TEN)?|DONG\s+DAU)\s*\)|DAU\s+CO\s+QUAN)",
    re.IGNORECASE,
)
_CLOSING_PHRASE_RE = re.compile(
    r"(?:TRAN\s+TRONG\s+CAM\s+ON|XIN\s+TRAN\s+TRONG|CO\s+HIEU\s+LUC\s+KE\s+TU\s+NGAY|"
    r"CHIU\s+TRACH\s+NHIEM\s+THI\s+HANH|NAY\s+KINH\s+TRINH)",
    re.IGNORECASE,
)
_PERSON_NAME_LINE_RE = re.compile(
    r"^[A-ZĐÀÁẢÃẠĂẰẮẲẴẶÂẦẤẨẪẬÈÉẺẼẸÊỀẾỂỄỆÌÍỈĨỊÒÓỎÕỌÔỒỐỔỖỘƠỜỚỞỠỢÙÚỦŨỤƯỪỨỬỮỰỲÝỶỸỴ]"
    r"[a-zđàáảãạăằắẳẵặâầấẩẫậèéẻẽẹêềếểễệìíỉĩịòóỏõọôồốổỗộơờớởỡợùúủũụưừứửữựỳýỷỹỵ]+"
    r"(?:\s+[A-ZĐÀÁẢÃẠĂẰẮẲẴẶÂẦẤẨẪẬÈÉẺẼẸÊỀẾỂỄỆÌÍỈĨỊÒÓỎÕỌÔỒỐỔỖỘƠỜỚỞỠỢÙÚỦŨỤƯỪỨỬỮỰỲÝỶỸỴ]"
    r"[a-zđàáảãạăằắẳẵặâầấẩẫậèéẻẽẹêềếểễệìíỉĩịòóỏõọôồốổỗộơờớởỡợùúủũụưừứửữựỳýỷỹỵ]+){1,4}$"
)

# --- Main document continuation clues ---
_CONTINUATION_SECTION_RE = re.compile(
    r"^\s*(?:DIEU\s+\d+|CHUONG\s+[IVX\d]+|MUC\s+\d+|KHOAN\s+\d+|"
    r"(?:II|III|IV|V|VI|VII|VIII|IX|X)\.\s+[A-Z]|"
    r"[2-9]\.\s+[A-Z]|[1-9]\d?\.[1-9]\s+[A-Z])",
    re.IGNORECASE,
)
_PAGE_NUMBERING_RE = re.compile(r"\bTRANG\s+\d+(?:\s*/\s*\d+)?\b", re.IGNORECASE)

# --- Appendix / attachment / drawing / second-doc markers ---
_APPENDIX_HEADING_RE = re.compile(
    r"^\s*(?:PHU\s+LUC(?:\s+(?:SO\s*)?(?:[IVX]+|\d+[A-Z]?))?|APPENDIX(?:\s+[IVX\d]+)?)"
    r"(?:\s*[:\.\-\(].*|\s*$)",
    re.IGNORECASE,
)
_KEM_THEO_RE = re.compile(
    r"(?:\(\s*KEM\s+THEO|BAN\s+HANH\s+KEM\s+THEO|KEM\s+THEO\s+"
    r"(?:CONG\s+VAN|QUYET\s+DINH|TO\s+TRINH|BAO\s+CAO|THONG\s+BAO))",
    re.IGNORECASE,
)
_TABLE_CLUE_RE = re.compile(
    r"(?:\bSTT\b|\bBANG\s+(?:KE|TONG\s+HOP|THONG\s+KE)\b|\bDON\s+VI\s+TINH\b|\bKHOI\s+LUONG\b|\bGHI\s+CHU\b)",
    re.IGNORECASE,
)

_ATTACHMENT_HEADING_RE = re.compile(
    r"(?:TAI\s+LIEU\s+(?:KEM\s+THEO|DINH\s+KEM)|HO\s+SO\s+(?:KEM\s+THEO|DINH\s+KEM)|"
    r"DANH\s+MUC\s+(?:HO\s+SO|TAI\s+LIEU|BAN\s+VE)|PHU\s+BIEU\b|BIEU\s+MAU\b)",
    re.IGNORECASE,
)
_WEAK_BOUNDARY_KEYWORD_RE = re.compile(
    r"^\s*(?:DANH\s+MUC|KEM\s+THEO|DINH\s+KEM|BANG\s+KE)\b",
    re.IGNORECASE,
)

_DRAWING_MARKERS_RE = re.compile(
    r"(?:\bBAN\s+VE\b|\bMAT\s+BANG\b|\bMAT\s+CAT\b|\bTRAC\s+DOC\b|\bTRAC\s+NGANG\b|"
    r"\bBINH\s+DO\b|\bTY\s+LE\s*[:\s]*1\s*:\s*\d+|\bKHUNG\s+TEN\b|\bSO\s+HIEU\s+BAN\s+VE\b|"
    r"\bBVTC\b|\bDRAWING\s*(?:NO\.?|TITLE)\b|\bSCALE\s*[:\s]*1\s*:\s*\d+|\bSHEET\s+\d+)",
    re.IGNORECASE,
)

# --- Second independent administrative document clues ---
_REPUBLIC_MARKER = "CONG HOA XA HOI CHU NGHIA VIET NAM"
_MOTTO_MARKER = "DOC LAP - TU DO - HANH PHUC"
_LABELED_DOC_NUM_RE = re.compile(
    r"(?:^|\b)SO\s*[:\.\-]?\s*\d{1,6}(?:/\d{4})?/[A-Z0-9\-\.]{2,25}",
    re.IGNORECASE,
)
_VN_DATE_LINE_RE = re.compile(
    r"\bNGAY\s+\d{1,2}\s+THANG\s+\d{1,2}\s+NAM\s+(?:19|20)\d{2}\b",
    re.IGNORECASE,
)
_NEW_DOC_TYPE_HEADING_RE = re.compile(
    r"^\s*(?:QUYET\s+DINH|TO\s+TRINH|CONG\s+VAN|THONG\s+BAO|BAO\s+CAO|BIEN\s+BAN|"
    r"NGHI\s+QUYET|KE\s+HOACH|CHI\s+THI|HOP\s+DONG|GIAY\s+MOI|PHUONG\s+AN|DE\s+AN)\b",
    re.IGNORECASE,
)


@dataclass(slots=True)
class PageBoundarySignals:
    """Extracted structural boundary indicators for a single page."""

    page_number: int
    line_count: int
    word_count: int
    ocr_confidence: float | None
    has_noi_nhan: bool = False
    has_luu_vt: bool = False
    has_signer_title: bool = False
    has_signer_name: bool = False
    has_stamp_clue: bool = False
    has_closing_phrase: bool = False
    closing_score: float = 0.0
    closing_signal_count: int = 0
    has_main_continuation: bool = False
    has_prose_continuation: bool = False
    appendix_heading: bool = False
    appendix_signals: int = 0
    attachment_signals: int = 0
    weak_attachment_only: bool = False
    drawing_signals: int = 0
    second_doc_signals: int = 0
    is_sparse_non_prose: bool = False
    low_ocr_quality: bool = False

    @property
    def has_strong_closing(self) -> bool:
        return self.closing_score >= 0.55 and self.closing_signal_count >= 2


@dataclass(slots=True)
class BoundaryStepDecision:
    """Incremental boundary assessment after processing pages 1..k."""

    should_stop: bool
    boundary: MainDocumentBoundary


class MainDocumentBoundaryDetector:
    """Multi-signal detector isolating the first main administrative document in a PDF."""

    def __init__(
        self,
        *,
        min_ocr_confidence_for_boundary: float = 0.60,
        early_stop_confidence: float = 0.85,
        max_scan_pages: int = 25,
    ) -> None:
        self.min_ocr_confidence_for_boundary = min_ocr_confidence_for_boundary
        self.early_stop_confidence = early_stop_confidence
        self.max_scan_pages = max(5, int(max_scan_pages))
        self._signals_cache: dict[tuple[object, ...], PageBoundarySignals] = {}

    def analyze_page(self, page: PageContent) -> PageBoundarySignals:
        """Inspect one page's text & metadata for closing, continuation, and attachment cues."""
        raw_input = page.raw_text or ""
        cache_key = (
            page.page_number,
            len(raw_input),
            raw_input[:128],
            raw_input[-128:] if len(raw_input) > 128 else "",
            page.text_source.value,
            page.ocr_confidence,
        )
        cached = self._signals_cache.get(cache_key)
        if cached is not None:
            return cached
        raw = normalize_unicode_nfc(raw_input)
        raw_lines = [ln.strip() for ln in raw.splitlines() if ln.strip()]
        upper_lines = [to_matching_upper(ln) for ln in raw_lines]
        words = raw.split()
        word_count = len(words)

        low_ocr = False
        if page.text_source == TextSource.OCR and page.ocr_confidence is not None:
            conf_norm = (
                page.ocr_confidence / 100.0
                if page.ocr_confidence > 1.0
                else page.ocr_confidence
            )
            if conf_norm < self.min_ocr_confidence_for_boundary:
                low_ocr = True
            ocr_conf_val: float | None = conf_norm
        else:
            ocr_conf_val = page.ocr_confidence

        if "\ufffd" in raw and len(raw) > 0:
            if raw.count("\ufffd") / len(raw) > 0.05:
                low_ocr = True

        # --- Footer / bottom closing analysis ---
        footer_slice_idx = max(0, len(upper_lines) - 20)
        footer_upper = upper_lines[footer_slice_idx:]
        footer_raw = raw_lines[footer_slice_idx:]

        has_noi_nhan = any(_NOI_NHAN_RE.match(u) for u in footer_upper)
        has_luu_vt = any(_LUU_OR_NHU_TREN_RE.match(u) for u in footer_upper)
        has_stamp_clue = any(_STAMP_OR_SIG_NOTE_RE.search(u) for u in footer_upper)
        has_closing_phrase = any(_CLOSING_PHRASE_RE.search(u) for u in footer_upper)

        has_signer_title = False
        has_signer_name = False
        for idx, u in enumerate(footer_upper):
            if _SIGNER_TITLE_RE.match(u):
                has_signer_title = True
                for look in range(idx + 1, min(idx + 5, len(footer_raw))):
                    cand_raw = footer_raw[look].strip(" .;,:")
                    if _PERSON_NAME_LINE_RE.match(cand_raw):
                        has_signer_name = True
                        break
                    if _STAMP_OR_SIG_NOTE_RE.search(footer_upper[look]):
                        has_stamp_clue = True

        closing_score = 0.0
        closing_cnt = 0
        if has_noi_nhan:
            closing_score += 0.35
            closing_cnt += 1
        if has_luu_vt:
            closing_score += 0.15
            closing_cnt += 1
        if has_signer_title:
            closing_score += 0.25
            closing_cnt += 1
        if has_signer_name:
            closing_score += 0.25
            closing_cnt += 1
        if has_stamp_clue:
            closing_score += 0.15
            closing_cnt += 1
        if has_closing_phrase:
            closing_score += 0.15
            closing_cnt += 1

        # --- Top-of-page analysis (appendix, attachment, drawing, second doc, continuation) ---
        top6_up = upper_lines[:6]
        top12_up = upper_lines[:12]
        full_up = "\n".join(upper_lines)

        appendix_heading = any(_APPENDIX_HEADING_RE.match(u) for u in top6_up)
        kem_theo_top = any(_KEM_THEO_RE.search(u) for u in top6_up)
        table_clues = sum(1 for u in upper_lines[:20] if _TABLE_CLUE_RE.search(u))
        appendix_signals = (
            (1 if appendix_heading else 0)
            + (1 if kem_theo_top else 0)
            + (1 if table_clues >= 1 else 0)
        )

        attach_top_hits = sum(1 for u in top6_up if _ATTACHMENT_HEADING_RE.search(u))
        attachment_signals = attach_top_hits + (1 if kem_theo_top else 0) + (
            1 if table_clues >= 2 else 0
        )

        # Weak isolated keyword without heading/corroboration
        weak_kw_top = any(_WEAK_BOUNDARY_KEYWORD_RE.match(u) for u in top6_up)
        weak_attachment_only = (
            weak_kw_top
            and not appendix_heading
            and attach_top_hits == 0
            and not kem_theo_top
        )

        drawing_matches = set(_DRAWING_MARKERS_RE.findall(full_up))
        drawing_signals = len(drawing_matches)

        # Second independent document clues in top 12 lines
        sec_cats = 0
        if any(_REPUBLIC_MARKER in u or _MOTTO_MARKER in u for u in top12_up):
            sec_cats += 1
        if any(_LABELED_DOC_NUM_RE.search(u) for u in top12_up):
            sec_cats += 1
        if any(_VN_DATE_LINE_RE.search(u) for u in top12_up):
            sec_cats += 1
        if any(_NEW_DOC_TYPE_HEADING_RE.match(u) for u in top12_up[:10]):
            sec_cats += 1

        # Main document continuation clues
        has_struct_cont = any(_CONTINUATION_SECTION_RE.match(u) for u in top12_up)
        has_page_num = any(_PAGE_NUMBERING_RE.search(u) for u in upper_lines)
        prose_lines = [ln for ln in raw_lines[:15] if len(ln.split()) >= 7]
        has_prose_cont = len(prose_lines) >= 2 and word_count >= 25
        has_main_continuation = has_struct_cont or has_page_num

        is_sparse_non_prose = (word_count < 25 and not has_struct_cont and not has_prose_cont)

        sig = PageBoundarySignals(
            page_number=page.page_number,
            line_count=len(raw_lines),
            word_count=word_count,
            ocr_confidence=ocr_conf_val,
            has_noi_nhan=has_noi_nhan,
            has_luu_vt=has_luu_vt,
            has_signer_title=has_signer_title,
            has_signer_name=has_signer_name,
            has_stamp_clue=has_stamp_clue,
            has_closing_phrase=has_closing_phrase,
            closing_score=round(min(1.0, closing_score), 4),
            closing_signal_count=closing_cnt,
            has_main_continuation=has_main_continuation,
            has_prose_continuation=has_prose_cont,
            appendix_heading=appendix_heading,
            appendix_signals=appendix_signals,
            attachment_signals=attachment_signals,
            weak_attachment_only=weak_attachment_only,
            drawing_signals=drawing_signals,
            second_doc_signals=sec_cats,
            is_sparse_non_prose=is_sparse_non_prose,
            low_ocr_quality=low_ocr,
        )
        if len(self._signals_cache) > 2048:
            self._signals_cache.clear()
        self._signals_cache[cache_key] = sig
        return sig

    def detect(
        self,
        pages: list[PageContent],
        *,
        total_pages: int | None = None,
        max_scan_pages: int | None = None,
    ) -> MainDocumentBoundary:
        """Detect the main document page span and any trailing appendix/attachment/drawing boundary."""
        ordered = sorted(pages, key=lambda p: p.page_number)
        known_total = total_pages or (ordered[-1].page_number if ordered else 0)
        eff_max_pages = max(2, int(max_scan_pages or self.max_scan_pages))
        was_prefix_capped = len(ordered) > eff_max_pages
        if was_prefix_capped:
            ordered = ordered[:eff_max_pages]
        if not ordered:
            return MainDocumentBoundary(
                start_page=1,
                end_page=1,
                main_pages=[],
                skipped_pages=[],
                is_uncertain=True,
                confidence=0.0,
                reasons=["Không có nội dung trang nào để xác định ranh giới văn bản chính."],
            )

        if known_total == 1 and len(ordered) == 1:
            sig1 = self.analyze_page(ordered[0])
            if sig1.low_ocr_quality:
                return MainDocumentBoundary(
                    start_page=1,
                    end_page=1,
                    main_pages=[ordered[0].page_number],
                    skipped_pages=[],
                    is_uncertain=False,
                    confidence=0.80,
                    reasons=["Văn bản 1 trang."],
                )
            return MainDocumentBoundary(
                start_page=ordered[0].page_number,
                end_page=ordered[0].page_number,
                main_pages=[ordered[0].page_number],
                skipped_pages=[],
                is_uncertain=False,
                confidence=1.0,
                reasons=["Văn bản 1 trang."],
            )

        signals_list = [self.analyze_page(p) for p in ordered]
        reasons: list[str] = []
        uncertain_pages: list[int] = []
        has_multiple_documents = False
        attachment_start_page: int | None = None
        attachment_kind: str | None = None
        is_uncertain = False
        boundary_conf = 0.95

        # Scan sequentially from page index 0 -> end without any fixed page-count limit
        for idx, sig in enumerate(signals_list):
            if idx == 0:
                if sig.low_ocr_quality and known_total > 1:
                    is_uncertain = True
                    uncertain_pages.append(sig.page_number)
                    reasons.append(
                        f"Trang {sig.page_number} có OCR chất lượng thấp, khó kiểm chứng kết cấu mở đầu."
                    )
                continue

            prev_sig = signals_list[idx - 1]

            # 1. Second independent administrative document (>= 2 distinct header categories)
            if sig.second_doc_signals >= 2:
                has_multiple_documents = True
                attachment_start_page = sig.page_number
                attachment_kind = "SECOND_DOCUMENT"
                if prev_sig.has_strong_closing or sig.second_doc_signals >= 3:
                    boundary_conf = 0.96
                else:
                    boundary_conf = 0.88
                reasons.append(
                    f"Phát hiện văn bản độc lập tiếp theo bắt đầu từ trang {sig.page_number} "
                    f"(chỉ giữ văn bản chính trang 1–{sig.page_number - 1})."
                )
                break

            # 2. Appendix boundary (Phụ lục / Appendix)
            if sig.appendix_heading:
                if sig.appendix_signals >= 2 or prev_sig.has_strong_closing or sig.is_sparse_non_prose:
                    attachment_start_page = sig.page_number
                    attachment_kind = "APPENDIX"
                    boundary_conf = 0.95 if prev_sig.has_strong_closing else 0.90
                    reasons.append(
                        f"Phát hiện Phụ lục bắt đầu từ trang {sig.page_number}."
                    )
                    break
                if sig.has_main_continuation:
                    is_uncertain = True
                    uncertain_pages.append(sig.page_number)
                    boundary_conf = 0.55
                    reasons.append(
                        f"Trang {sig.page_number} có tiêu đề Phụ lục nhưng vẫn xuất hiện dấu hiệu tiếp nối nội dung chính."
                    )
                    break
                attachment_start_page = sig.page_number
                attachment_kind = "APPENDIX"
                boundary_conf = 0.87
                reasons.append(f"Phát hiện tiêu đề Phụ lục đầu trang {sig.page_number}.")
                break

            # 3. Attachment boundary (Tài liệu kèm theo / Hồ sơ đính kèm / Danh mục hồ sơ)
            if sig.attachment_signals >= 2 or (
                sig.attachment_signals >= 1 and prev_sig.has_strong_closing
            ):
                if sig.has_main_continuation and not prev_sig.has_strong_closing:
                    is_uncertain = True
                    uncertain_pages.append(sig.page_number)
                    boundary_conf = 0.55
                    reasons.append(
                        f"Trang {sig.page_number} có dấu hiệu mâu thuẫn giữa tài liệu đính kèm và tiếp nối văn bản chính."
                    )
                    break
                attachment_start_page = sig.page_number
                attachment_kind = "ATTACHMENT"
                boundary_conf = 0.93 if prev_sig.has_strong_closing else 0.88
                reasons.append(
                    f"Phát hiện tài liệu đính kèm bắt đầu từ trang {sig.page_number}."
                )
                break

            # 4. Technical drawing / CAD sheet boundary
            if sig.drawing_signals >= 2 or (
                sig.drawing_signals >= 1 and (sig.is_sparse_non_prose or prev_sig.has_strong_closing)
            ):
                attachment_start_page = sig.page_number
                attachment_kind = "DRAWING"
                boundary_conf = 0.94 if prev_sig.has_strong_closing or sig.drawing_signals >= 2 else 0.88
                reasons.append(
                    f"Phát hiện bản vẽ kỹ thuật bắt đầu từ trang {sig.page_number}."
                )
                break

            # 5. Strong main closing followed by sparse graphic/scan page (drawing/scan plate without title text)
            if prev_sig.has_strong_closing and sig.is_sparse_non_prose and not sig.low_ocr_quality:
                attachment_start_page = sig.page_number
                attachment_kind = "DRAWING"
                boundary_conf = 0.88
                reasons.append(
                    f"Trang {prev_sig.page_number} có chữ ký/Nơi nhận hoàn chỉnh và trang {sig.page_number} là trang hình/bản vẽ ít chữ."
                )
                break

            # 6. Uncertain conditions (do NOT guess):
            # 6a. Single uncorroborated weak keyword like DANH MUC / KEM THEO
            if sig.weak_attachment_only:
                is_uncertain = True
                uncertain_pages.append(sig.page_number)
                boundary_conf = 0.52
                reasons.append(
                    f"Trang {sig.page_number} chỉ có từ khóa đơn lẻ yếu, chưa đủ căn cứ tách phụ lục."
                )
                break

            # 6b. Low OCR quality on a multi-page page makes boundary unverified
            if sig.low_ocr_quality:
                is_uncertain = True
                uncertain_pages.append(sig.page_number)
                boundary_conf = 0.50
                reasons.append(
                    f"Trang {sig.page_number} có chất lượng OCR thấp, không thể xác nhận chắc chắn ranh giới."
                )
                break

            # 6c. Strong closing on prior page followed by unexpected full prose without attachment or new-doc marker
            if prev_sig.has_strong_closing and (sig.has_prose_continuation or sig.has_main_continuation):
                is_uncertain = True
                uncertain_pages.append(sig.page_number)
                boundary_conf = 0.54
                reasons.append(
                    f"Trang {prev_sig.page_number} có dấu hiệu kết thúc (chữ ký/Nơi nhận) nhưng trang {sig.page_number} vẫn tiếp tục đoạn văn."
                )
                break

        # Build main_pages & skipped_pages
        processed_page_nums = [p.page_number for p in ordered]
        if attachment_start_page is not None and not is_uncertain:
            main_pages = [n for n in processed_page_nums if n < attachment_start_page]
            if not main_pages:
                main_pages = [processed_page_nums[0]]
            last_main = main_pages[-1]
            skipped_pages = [n for n in range(attachment_start_page, known_total + 1)]
        elif is_uncertain:
            cutoff = uncertain_pages[0] if uncertain_pages else processed_page_nums[-1]
            main_pages = [n for n in processed_page_nums if n < cutoff]
            if not main_pages:
                main_pages = [processed_page_nums[0]]
            last_main = main_pages[-1]
            skipped_pages = []
        elif was_prefix_capped or (
            known_total > processed_page_nums[-1] and len(ordered) >= eff_max_pages
        ):
            main_pages = processed_page_nums
            last_main = main_pages[-1]
            skipped_pages = [n for n in range(last_main + 1, known_total + 1)]
            attachment_start_page = skipped_pages[0] if skipped_pages else None
            attachment_kind = "SMART_EARLY_STOP" if skipped_pages else attachment_kind
            reasons.append(
                f"Giới hạn kiểm tra ranh giới tối đa {eff_max_pages}/{known_total} trang đầu để tối ưu O(1)."
            )
        else:
            main_pages = processed_page_nums
            last_main = main_pages[-1]
            skipped_pages = []
            if not reasons:
                reasons.append(
                    f"Toàn bộ {len(main_pages)} trang thuộc văn bản chính (không phát hiện phụ lục/đính kèm)."
                )

        return MainDocumentBoundary(
            start_page=main_pages[0],
            end_page=last_main,
            main_pages=main_pages,
            skipped_pages=skipped_pages,
            attachment_start_page=attachment_start_page,
            attachment_kind=attachment_kind,
            has_multiple_documents=has_multiple_documents,
            is_uncertain=is_uncertain,
            uncertain_pages=uncertain_pages,
            confidence=round(boundary_conf, 4),
            reasons=reasons,
        )

    def evaluate_prefix(
        self,
        pages_so_far: list[PageContent],
        *,
        total_pages: int,
        max_scan_pages: int | None = None,
    ) -> BoundaryStepDecision:
        """Evaluate pages processed so far to decide whether sequential OCR can stop early in O(1)."""
        eff_max_pages = max(2, int(max_scan_pages or self.max_scan_pages))
        boundary = self.detect(
            pages_so_far,
            total_pages=total_pages,
            max_scan_pages=eff_max_pages,
        )
        last_seen = max((p.page_number for p in pages_so_far), default=0)
        can_stop = (
            boundary.attachment_start_page is not None
            and not boundary.is_uncertain
            and boundary.confidence >= self.early_stop_confidence
            and boundary.attachment_start_page <= last_seen
            and last_seen < total_pages
        ) or (len(pages_so_far) >= eff_max_pages and last_seen < total_pages)
        return BoundaryStepDecision(should_stop=can_stop, boundary=boundary)
