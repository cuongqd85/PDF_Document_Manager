---
name: "PDF Document Manager"
description: "A crisp, paper-white 3-column desktop workspace design system for Vietnamese administrative and project PDF document management, OCR verification, and metadata inspection."
---

## Overview

PDF Document Manager is built for administrative officers, project coordinators, and document controllers who process high volumes of Vietnamese official dispatches (*công văn*), decisions (*quyết định*), and project dossiers. The visual language is **Editorial Utility**: bright paper-white work surfaces, soft slate-tinted sidebars, 1px hairline structural borders, and calm cobalt-indigo accents that keep focus on document legibility and fast verification.

Every visual decision prioritizes scanning speed, Vietnamese diacritic clarity, and zero-clutter density. Color is reserved for interactive focus and semantic verification states—never decoration.

## Colors

The palette pairs a bright paper-white canvas (`#FFFFFF`) and soft slate-tinted sidebars (`#F8FAFC`) with a calm cobalt-indigo primary accent (`#1A40C2`) for active navigation, primary actions, and focused rows. Semantic status roles communicate verification and OCR confidence at a glance:

- **Verified (Emerald):** Confirms human-verified administrative metadata and passing OCR quality.
- **Warning (Amber):** Flags low-confidence OCR fields or documents awaiting review (*Chờ kiểm duyệt*).
- **Danger (Rose):** Highlights failed OCR, missing required fields, or urgent/error states.

```yaml
colors:
  verified: "#047857"
  on-verified: "#FFFFFF"
  verified-container: "#ECFDF5"
  on-verified-container: "#065F46"
  warning: "#B45309"
  on-warning: "#FFFFFF"
  warning-container: "#FFFBEB"
  on-warning-container: "#92400E"
  danger: "#BE123C"
  on-danger: "#FFFFFF"
  danger-container: "#FFF1F2"
  on-danger-container: "#9F1239"
  light:
    primary: "#1A40C2"
    on-primary: "#FFFFFF"
    primary-container: "#EEF2FF"
    on-primary-container: "#1E3A8A"
    secondary: "#515B8E"
    on-secondary: "#FFFFFF"
    secondary-container: "#E2E8F0"
    on-secondary-container: "#334155"
    error: "#BA1A1A"
    on-error: "#FFFFFF"
    error-container: "#FFDAD6"
    on-error-container: "#93000A"
    background: "#F8FAFC"
    on-background: "#0F172A"
    surface: "#FFFFFF"
    surface-container-lowest: "#FFFFFF"
    surface-container-low: "#F8FAFC"
    surface-container: "#F1F5F9"
    surface-container-high: "#E2E8F0"
    on-surface: "#0F172A"
    on-surface-variant: "#475569"
    outline: "#94A3B8"
    outline-variant: "#E2E8F0"
    inverse-surface: "#1E293B"
    inverse-on-surface: "#F8FAFC"
  dark:
    primary: "#B8C3FF"
    on-primary: "#002388"
    primary-container: "#3B5BDB"
    on-primary-container: "#E2E5FF"
    secondary: "#B9C4FD"
    on-secondary: "#222D5D"
    secondary-container: "#394475"
    on-secondary-container: "#E2E8F0"
    error: "#FFB4AB"
    on-error: "#690005"
    error-container: "#93000A"
    on-error-container: "#FFDAD6"
    background: "#12131A"
    on-background: "#E2E1EC"
    surface: "#12131A"
    surface-container-lowest: "#0C0E15"
    surface-container-low: "#1A1B23"
    surface-container: "#1E1F27"
    surface-container-high: "#282932"
    on-surface: "#E2E1EC"
    on-surface-variant: "#C4C5D6"
    outline: "#8E90A0"
    outline-variant: "#444654"
    inverse-surface: "#E2E1EC"
    inverse-on-surface: "#2F3038"
```

## Typography

Vietnamese administrative text requires generous diacritic clearance and unambiguous glyph distinction. **Be Vietnam Pro** serves both `headline` and `body` roles because its stacked Vietnamese tone marks remain crisp even at compact `12px` table densities. **JetBrains Mono** is used exclusively for `mono` roles—document numbers (*Số hiệu*), ISO/Vietnamese dates, confidence percentages, and page counters (`01 / 14`)—paired with `tabular-nums` so columns align vertically.

```yaml
typography:
  headline-lg:
    fontFamily: "Be Vietnam Pro"
    fontSize: 20px
    fontWeight: 600
    lineHeight: 28px
    letterSpacing: -0.2px
  headline-md:
    fontFamily: "Be Vietnam Pro"
    fontSize: 16px
    fontWeight: 600
    lineHeight: 24px
    letterSpacing: -0.1px
  headline-sm:
    fontFamily: "Be Vietnam Pro"
    fontSize: 14px
    fontWeight: 600
    lineHeight: 20px
    letterSpacing: 0px
  body-md:
    fontFamily: "Be Vietnam Pro"
    fontSize: 13px
    fontWeight: 400
    lineHeight: 20px
    letterSpacing: 0px
  body-sm:
    fontFamily: "Be Vietnam Pro"
    fontSize: 12px
    fontWeight: 400
    lineHeight: 18px
    letterSpacing: 0px
  label-lg:
    fontFamily: "Be Vietnam Pro"
    fontSize: 13px
    fontWeight: 500
    lineHeight: 18px
    letterSpacing: 0px
  label-md:
    fontFamily: "Be Vietnam Pro"
    fontSize: 12px
    fontWeight: 500
    lineHeight: 16px
    letterSpacing: 0px
  label-sm:
    fontFamily: "Be Vietnam Pro"
    fontSize: 12px
    fontWeight: 600
    lineHeight: 14px
    letterSpacing: 0.2px
  mono-md:
    fontFamily: "JetBrains Mono"
    fontSize: 12px
    fontWeight: 500
    lineHeight: 18px
    letterSpacing: 0px
  mono-sm:
    fontFamily: "JetBrains Mono"
    fontSize: 12px
    fontWeight: 500
    lineHeight: 16px
    letterSpacing: 0px
```

## Layout & Spacing

The desktop workspace uses a **3-Column Split Grid** designed for a `1440×900` viewport:

1. **Left Sidebar (`264px`, collapsible):** App header with quick KPI pill, primary navigation views (*Tổng quan*, *Kho văn bản*, *Kiểm duyệt*, *Thư mục quét*), collapsible project & watched folder tree, and compact metadata filters.
2. **Center Workspace (`1fr` fluid width):** Sticky top toolbar with instant Vietnamese search, active filter chips, density toggle (`Gọn` / `Thoáng`), and primary actions; split vertically or horizontally into a scannable document table and an inline PDF page preview pane.
3. **Right Inspector & OCR Panel (`380px`, collapsible):** Tabbed detail inspector (*Thông tin & Sửa*, *OCR & Trích xuất*, *Lịch sử*) with sticky action footer.

**Responsive & Density Behavior:** Below `1280px`, the right inspector collapses into a slide-over drawer; below `1024px`, the left sidebar collapses into a toggleable navigation drawer. A `4px` base spacing grid governs all padding and gaps, keeping internal control padding (`6px–12px`) distinct from panel gutters (`16px–24px`).

```yaml
spacing:
  xs: 4px
  sm: 8px
  md: 12px
  lg: 16px
  xl: 20px
  2xl: 24px
  3xl: 32px
```

## Elevation & Depth

Hierarchy relies on **tonal surface contrast and 1px hairline borders** (`outline-variant: #E2E8F0`) rather than drop shadows. Sidebars sit on `surface-container-low` (`#F8FAFC`), while the active document table, PDF canvas frame, and inspector form fields sit on crisp `surface` (`#FFFFFF`). Elevated overlays (dropdowns, drawers) use a minimal `1px` border paired with a subtle ambient shadow.

## Shapes

Corners are crisp and restrained to preserve an architectural, document-centric feel. Buttons, inputs, and table rows use `6px–8px` radii, while status pills and KPI chips use `full` pill radii.

```yaml
rounded:
  sm: 4px
  DEFAULT: 6px
  md: 8px
  lg: 12px
  full: 9999px
```

## Motion & Micro-interaction

Transitions are immediate and utilitarian. Hover highlights, tab switches, and field-lock toggles complete within `120ms`. Collapsible sidebars and drawers decelerate smoothly over `200ms`. All motion honors `prefers-reduced-motion` and animates only `transform`, `opacity`, and `color`.

```yaml
motion:
  state-change:
    duration: 120ms
    delay: 0ms
    timingFunction: ease-out
  panel-slide:
    duration: 200ms
    delay: 0ms
    timingFunction: cubic-bezier(0.2, 0, 0, 1)
```

## Voice & Content Strategy

- **Tone:** Precise, neutral, and administrative. Every label uses standard Vietnamese document terminology (*Số hiệu*, *Trích yếu*, *Cơ quan ban hành*, *Người ký*, *Độ khẩn*).
- **Action Labels:** Verb-first and outcome-specific (*Quét thư mục*, *Xuất Excel*, *Xác nhận đạt*, *Lưu thay đổi*, *Chạy OCR*, *Trích xuất lại*).
- **Numbers & Dates:** Dates use `DD/MM/YYYY` in `JetBrains Mono` with `tabular-nums`. Confidence scores display as integer percentages (`98%`).
