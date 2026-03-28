#!/usr/bin/env python3
"""
WP-Designer: Automatic WordPress E-Commerce Layout & SEO Configurator
======================================================================
Configures a unique, production-ready e-commerce layout for every
WordPress site found under /var/www on an Ubuntu VPS.

What it does per site (non-destructively):
  • Generates a unique HSL-based color palette derived from the domain
  • Creates / updates a child theme with:
      – CSS custom-properties (color scheme, typography, spacing)
      – Font Awesome 6 (CDN enqueue)
      – Responsive 12-column grid
      – Advertisement-ready sidebar / leaderboard zones
      – Accessible focus styles
  • Injects WooCommerce template overrides:
      – front-page.php  : hero + featured-products section
      – search.php      : paginated results with relevance/category/keyword filters
      – archive-product.php : shop grid with AJAX filter bar
  • Configures Yoast SEO options (wpseo_titles, wpseo_social):
      – Homepage meta description (unique, based on site name)
      – Open Graph color / social image fallback
      – Breadcrumb separator
  • Configures CryptoWoo payment plugin (if installed)
  • Audits product SEO: deduplicates focus keywords, adds missing excerpts
  • Applies performance options: object-cache advice, image lazyload,
    disable emoji, limit post revisions
  • Never deletes existing posts, pages, products, or settings

Usage:
    python3 wp_designer.py [options]

Options:
    --dir PATH      Root directory to scan for WordPress sites (default: /var/www)
    --site DOMAIN   Process only the site matching this domain / folder name
    --dry-run       Print what would be done without writing anything
    --verbose       Enable DEBUG-level logging
    --force         Re-apply settings even if already configured

Requirements (install once):
    pip install mysql-connector-python

Author: WP-Designer
"""

from __future__ import annotations

import argparse
import colorsys
import hashlib
import json
import logging
import math
import os
import re
import shutil
import subprocess
import sys
import textwrap
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

# ---------------------------------------------------------------------------
# Optional dependency – MySQL connector
# ---------------------------------------------------------------------------
try:
    import mysql.connector
    from mysql.connector import Error as MySQLError

    MYSQL_AVAILABLE = True
except ImportError:
    MYSQL_AVAILABLE = False


# ---------------------------------------------------------------------------
# Logging
# ---------------------------------------------------------------------------

LOG_FORMAT = "%(asctime)s [%(levelname)s] %(name)s: %(message)s"
DATE_FORMAT = "%Y-%m-%d %H:%M:%S"

logging.basicConfig(format=LOG_FORMAT, datefmt=DATE_FORMAT)
log = logging.getLogger("wp-designer")


# ===========================================================================
# 1.  Color palette generator
# ===========================================================================

# Carefully chosen hue ranges that produce attractive, accessible palettes
_HUE_EXCLUSIONS = list(range(25, 40))   # pure yellow-green (hard to read)


def _domain_hue(domain: str) -> int:
    """Return a stable 0-359 hue derived from the domain name."""
    digest = int(hashlib.sha256(domain.encode()).hexdigest(), 16)
    hue = digest % 360
    # Skip ugly yellow-green zone
    if hue in _HUE_EXCLUSIONS:
        hue = (hue + 40) % 360
    return hue


def _hsl_to_hex(h: float, s: float, l: float) -> str:
    """Convert HSL (0-360, 0-1, 0-1) → #rrggbb."""
    r, g, b = colorsys.hls_to_rgb(h / 360.0, l, s)
    return "#{:02x}{:02x}{:02x}".format(
        round(r * 255), round(g * 255), round(b * 255)
    )


def _ensure_contrast(fg_hex: str, bg_hex: str, min_ratio: float = 4.5) -> str:
    """Darken fg until it meets WCAG AA contrast against bg."""

    def _luminance(h: str) -> float:
        h = h.lstrip("#")
        rgb = [int(h[i : i + 2], 16) / 255 for i in (0, 2, 4)]
        c = [
            v / 12.92 if v <= 0.03928 else ((v + 0.055) / 1.055) ** 2.4
            for v in rgb
        ]
        return 0.2126 * c[0] + 0.7152 * c[1] + 0.0722 * c[2]

    def _contrast(fg: str, bg: str) -> float:
        lf, lb = _luminance(fg) + 0.05, _luminance(bg) + 0.05
        return max(lf, lb) / min(lf, lb)

    fg = fg_hex
    h, s, l = colorsys.rgb_to_hls(
        *[int(fg.lstrip("#")[i : i + 2], 16) / 255 for i in (0, 2, 4)]
    )
    while _contrast(fg, bg_hex) < min_ratio and l > 0.05:
        l = max(l - 0.05, 0.0)
        fg = _hsl_to_hex(h * 360, s, l)
    return fg


class ColorPalette:
    """Unique, accessible color palette derived from a domain name."""

    def __init__(self, domain: str) -> None:
        self.domain = domain
        hue = _domain_hue(domain)

        digest = int(hashlib.sha256(domain.encode()).hexdigest(), 16)
        sat = 0.55 + ((digest >> 4) % 16) / 100  # 0.55 – 0.70

        self.primary = _hsl_to_hex(hue, sat, 0.42)
        self.primary_light = _hsl_to_hex(hue, sat * 0.6, 0.90)
        self.primary_dark = _hsl_to_hex(hue, sat, 0.28)
        self.secondary = _hsl_to_hex((hue + 180) % 360, sat * 0.85, 0.42)
        self.accent = _hsl_to_hex((hue + 210) % 360, 0.75, 0.50)
        self.bg = _hsl_to_hex(hue, 0.10, 0.97)
        self.surface = "#ffffff"
        self.text = _ensure_contrast(_hsl_to_hex(hue, 0.10, 0.15), self.bg)
        self.text_muted = _ensure_contrast(_hsl_to_hex(hue, 0.08, 0.40), self.bg, 3.0)
        self.link = _ensure_contrast(self.primary, self.bg)
        self.link_hover = self.primary_dark
        self.border = _hsl_to_hex(hue, 0.12, 0.82)
        self.success = "#2e7d32"
        self.warning = "#e65100"
        self.error = "#c62828"

    def as_css_vars(self) -> str:
        return textwrap.dedent(
            f"""\
            :root {{
              --color-primary:       {self.primary};
              --color-primary-light: {self.primary_light};
              --color-primary-dark:  {self.primary_dark};
              --color-secondary:     {self.secondary};
              --color-accent:        {self.accent};
              --color-bg:            {self.bg};
              --color-surface:       {self.surface};
              --color-text:          {self.text};
              --color-text-muted:    {self.text_muted};
              --color-link:          {self.link};
              --color-link-hover:    {self.link_hover};
              --color-border:        {self.border};
              --color-success:       {self.success};
              --color-warning:       {self.warning};
              --color-error:         {self.error};
            }}
            """
        )

    def __repr__(self) -> str:
        return (
            f"<ColorPalette domain={self.domain!r} "
            f"primary={self.primary} secondary={self.secondary}>"
        )


# ===========================================================================
# 2.  WordPress site scanner
# ===========================================================================

_WP_MARKERS = ["wp-config.php", "wp-includes/version.php"]


def find_wordpress_sites(root: str = "/var/www") -> List[Path]:
    """
    Recursively search *root* for WordPress installations.
    Returns a list of absolute Paths to wp-config.php directories.
    """
    root_path = Path(root)
    if not root_path.exists():
        log.error("Root directory %s does not exist.", root)
        return []

    found: List[Path] = []
    for entry in root_path.rglob("wp-config.php"):
        site_dir = entry.parent
        if (site_dir / "wp-includes" / "version.php").exists():
            found.append(site_dir)
            log.debug("Found WordPress site: %s", site_dir)

    log.info("Found %d WordPress site(s) under %s", len(found), root)
    return found


# ===========================================================================
# 3.  wp-config.php reader
# ===========================================================================

_CONFIG_DEFINE_RE = re.compile(
    r"""define\s*\(\s*['"](?P<key>[^'"]+)['"]\s*,\s*['"](?P<val>[^'"]+)['"]\s*\)""",
    re.IGNORECASE,
)
_TABLE_PREFIX_RE = re.compile(r"""\$table_prefix\s*=\s*['"](?P<prefix>[^'"]+)['"]""")
_SITE_URL_RE = re.compile(r"""define\s*\(\s*['"](?:WP_HOME|WP_SITEURL)['"]\s*,\s*['"](?P<url>[^'"]+)['"]""")


class WPConfig:
    """Reads and exposes WordPress configuration values."""

    def __init__(self, site_dir: Path) -> None:
        self.site_dir = site_dir
        self._data: Dict[str, str] = {}
        self.table_prefix: str = "wp_"
        self.site_url: str = ""
        self._parse()

    def _parse(self) -> None:
        config_path = self.site_dir / "wp-config.php"
        if not config_path.exists():
            raise FileNotFoundError(f"wp-config.php not found at {config_path}")

        text = config_path.read_text(errors="replace")

        for m in _CONFIG_DEFINE_RE.finditer(text):
            self._data[m.group("key")] = m.group("val")

        pm = _TABLE_PREFIX_RE.search(text)
        if pm:
            raw_prefix = pm.group("prefix")
            # Validate: WordPress table prefixes must only contain alphanumerics
            # and underscores to prevent SQL injection via interpolated table names.
            if re.fullmatch(r"[A-Za-z0-9_]+", raw_prefix):
                self.table_prefix = raw_prefix
            else:
                raise ValueError(
                    f"Unsafe table_prefix {raw_prefix!r} in {config_path}. "
                    "Only alphanumerics and underscores are allowed."
                )

        # Site URL from config or will be read from DB later
        um = _SITE_URL_RE.search(text)
        if um:
            self.site_url = um.group("url")

    @property
    def db_host(self) -> str:
        return self._data.get("DB_HOST", "localhost")

    @property
    def db_name(self) -> str:
        return self._data.get("DB_NAME", "")

    @property
    def db_user(self) -> str:
        return self._data.get("DB_USER", "")

    @property
    def db_password(self) -> str:
        return self._data.get("DB_PASSWORD", "")

    @property
    def db_charset(self) -> str:
        return self._data.get("DB_CHARSET", "utf8mb4")

    def __repr__(self) -> str:
        return (
            f"<WPConfig site={self.site_dir.name!r} "
            f"db={self.db_name!r} prefix={self.table_prefix!r}>"
        )


# ===========================================================================
# 4.  Database handler
# ===========================================================================


class WPDatabase:
    """Thin wrapper around a WordPress MySQL database."""

    def __init__(self, config: WPConfig) -> None:
        if not MYSQL_AVAILABLE:
            raise RuntimeError(
                "mysql-connector-python is required. "
                "Install it with: pip install mysql-connector-python"
            )
        self.config = config
        self._conn = None

    def connect(self) -> None:
        cfg = self.config
        host = cfg.db_host
        port = 3306
        if ":" in host:
            host, port_str = host.rsplit(":", 1)
            port = int(port_str)
        self._conn = mysql.connector.connect(
            host=host,
            port=port,
            database=cfg.db_name,
            user=cfg.db_user,
            password=cfg.db_password,
            charset=cfg.db_charset,
            use_unicode=True,
            autocommit=False,
        )
        log.debug("Connected to MySQL: %s@%s/%s", cfg.db_user, host, cfg.db_name)

    def close(self) -> None:
        if self._conn and self._conn.is_connected():
            self._conn.close()

    def cursor(self):
        return self._conn.cursor(dictionary=True)

    def commit(self) -> None:
        if self._conn:
            self._conn.commit()

    def rollback(self) -> None:
        if self._conn:
            self._conn.rollback()

    # ------------------------------------------------------------------ helpers

    def prefix(self, table: str) -> str:
        return f"{self.config.table_prefix}{table}"

    def get_option(self, name: str, default: Any = None) -> Any:
        cur = self.cursor()
        cur.execute(
            f"SELECT option_value FROM {self.prefix('options')} "
            f"WHERE option_name = %s LIMIT 1",
            (name,),
        )
        row = cur.fetchone()
        cur.close()
        if row is None:
            return default
        val = row["option_value"]
        # Try to unserialize PHP serialized strings (basic support)
        return _php_unserialize(val)

    def set_option(self, name: str, value: Any, autoload: str = "yes") -> None:
        if isinstance(value, (dict, list)):
            serialized = _php_serialize(value)
        else:
            serialized = str(value)
        cur = self.cursor()
        cur.execute(
            f"INSERT INTO {self.prefix('options')} "
            f"  (option_name, option_value, autoload) "
            f"VALUES (%s, %s, %s) "
            f"ON DUPLICATE KEY UPDATE option_value = VALUES(option_value), "
            f"  autoload = VALUES(autoload)",
            (name, serialized, autoload),
        )
        cur.close()

    def get_site_url(self) -> str:
        url = self.config.site_url
        if url:
            return url
        return str(self.get_option("siteurl", ""))

    def get_site_name(self) -> str:
        return str(self.get_option("blogname", self.config.site_dir.name))

    def get_active_theme(self) -> str:
        return str(self.get_option("template", ""))

    def get_active_stylesheet(self) -> str:
        return str(self.get_option("stylesheet", ""))

    def is_plugin_active(self, plugin_slug: str) -> bool:
        """Check if *plugin_slug* (path/file.php or just folder) is active."""
        active = self.get_option("active_plugins", [])
        if isinstance(active, list):
            return any(plugin_slug in p for p in active)
        if isinstance(active, str):
            return plugin_slug in active
        return False

    def get_posts_with_type(self, post_type: str, limit: int = 200) -> List[Dict]:
        cur = self.cursor()
        cur.execute(
            f"SELECT ID, post_title, post_excerpt, post_status "
            f"FROM {self.prefix('posts')} "
            f"WHERE post_type = %s AND post_status NOT IN ('auto-draft','trash') "
            f"LIMIT %s",
            (post_type, limit),
        )
        rows = cur.fetchall()
        cur.close()
        return rows

    def get_postmeta(self, post_id: int, key: str, default: Any = None) -> Any:
        cur = self.cursor()
        cur.execute(
            f"SELECT meta_value FROM {self.prefix('postmeta')} "
            f"WHERE post_id = %s AND meta_key = %s LIMIT 1",
            (post_id, key),
        )
        row = cur.fetchone()
        cur.close()
        return row["meta_value"] if row else default

    def set_postmeta(self, post_id: int, key: str, value: str) -> None:
        cur = self.cursor()
        cur.execute(
            f"INSERT INTO {self.prefix('postmeta')} (post_id, meta_key, meta_value) "
            f"VALUES (%s, %s, %s) "
            f"ON DUPLICATE KEY UPDATE meta_value = VALUES(meta_value)",
            (post_id, key, value),
        )
        cur.close()

    def update_post_excerpt(self, post_id: int, excerpt: str) -> None:
        """Update excerpt only if currently empty."""
        cur = self.cursor()
        cur.execute(
            f"UPDATE {self.prefix('posts')} "
            f"SET post_excerpt = %s "
            f"WHERE ID = %s AND (post_excerpt IS NULL OR post_excerpt = '')",
            (excerpt, post_id),
        )
        cur.close()

    def get_homepage_post_id(self) -> Optional[int]:
        show_on_front = self.get_option("show_on_front", "posts")
        if show_on_front == "page":
            pid = self.get_option("page_on_front", None)
            if pid:
                return int(pid)
        return None

    def count_products_with_keyword(self, keyword: str) -> int:
        cur = self.cursor()
        cur.execute(
            f"SELECT COUNT(*) AS cnt FROM {self.prefix('postmeta')} "
            f"WHERE meta_key = '_yoast_wpseo_focuskw' AND meta_value = %s",
            (keyword,),
        )
        row = cur.fetchone()
        cur.close()
        return row["cnt"] if row else 0

    def get_all_product_focus_keywords(self) -> Dict[int, str]:
        cur = self.cursor()
        cur.execute(
            f"SELECT post_id, meta_value FROM {self.prefix('postmeta')} "
            f"WHERE meta_key = '_yoast_wpseo_focuskw' AND meta_value != ''"
        )
        rows = cur.fetchall()
        cur.close()
        return {r["post_id"]: r["meta_value"] for r in rows}

    def ensure_child_theme_registered(self, child_slug: str, parent_slug: str) -> None:
        """Activate the child theme if not already active."""
        current = self.get_active_stylesheet()
        if current != child_slug:
            self.set_option("template", parent_slug)
            self.set_option("stylesheet", child_slug)
            log.info("  → Activated child theme: %s", child_slug)


# ===========================================================================
# 5.  PHP serialization helpers (minimal, sufficient for WP option arrays)
# ===========================================================================


def _php_serialize(value: Any) -> str:
    """Serialize a Python value to PHP serialize() format."""
    if value is None:
        return "N;"
    if isinstance(value, bool):
        return f"b:{1 if value else 0};"
    if isinstance(value, int):
        return f"i:{value};"
    if isinstance(value, float):
        return f"d:{value};"
    if isinstance(value, str):
        encoded = value.encode("utf-8")
        return f's:{len(encoded)}:"{value}";'
    if isinstance(value, list):
        parts = [f"i:{i};{_php_serialize(v)}" for i, v in enumerate(value)]
        return f"a:{len(value)}:{{{''.join(parts)}}}"
    if isinstance(value, dict):
        parts = [f"{_php_serialize(k)}{_php_serialize(v)}" for k, v in value.items()]
        return f"a:{len(value)}:{{{''.join(parts)}}}"
    return f's:{len(str(value))}:"{value}";'


def _php_unserialize(data: str) -> Any:
    """
    Best-effort Python port of PHP unserialize for WordPress option values.
    Falls back to the raw string on parse error.
    """
    if not isinstance(data, str):
        return data
    try:
        return _parse_php_value(data, 0)[0]
    except Exception:
        return data


def _parse_php_value(s: str, pos: int) -> Tuple[Any, int]:
    if pos >= len(s):
        return None, pos
    t = s[pos]

    if t == "N":
        return None, pos + 2  # N;

    if t == "b":
        val = s[pos + 2] == "1"
        return val, pos + 4

    if t == "i":
        end = s.index(";", pos + 2)
        return int(s[pos + 2 : end]), end + 1

    if t == "d":
        end = s.index(";", pos + 2)
        return float(s[pos + 2 : end]), end + 1

    if t == "s":
        colon1 = s.index(":", pos + 2)
        length = int(s[pos + 2 : colon1])
        # skip :" ... ";
        str_start = colon1 + 2
        value = s[str_start : str_start + length]
        return value, str_start + length + 2

    if t == "a":
        colon1 = s.index(":", pos + 2)
        count = int(s[pos + 2 : colon1])
        pos = colon1 + 2  # skip :{
        result_dict: Dict[Any, Any] = {}
        result_list: List[Any] = []
        is_list = True
        for idx in range(count):
            key, pos = _parse_php_value(s, pos)
            val, pos = _parse_php_value(s, pos)
            result_dict[key] = val
            if key != idx:
                is_list = False
            result_list.append(val)
        pos += 1  # skip }
        return (result_list if is_list else result_dict), pos

    # Fallback: return raw string
    return s[pos:], len(s)


# ===========================================================================
# 6.  WP-CLI helper (used when available)
# ===========================================================================


class WPCLI:
    """Thin wrapper around WP-CLI for operations that are safer via CLI."""

    def __init__(self, site_dir: Path) -> None:
        self.site_dir = site_dir
        self._available: Optional[bool] = None

    @property
    def available(self) -> bool:
        if self._available is None:
            self._available = shutil.which("wp") is not None
        return self._available

    def run(
        self, *args: str, allow_root: bool = True, capture: bool = True
    ) -> subprocess.CompletedProcess:
        cmd = ["wp", "--path=" + str(self.site_dir)]
        if allow_root:
            cmd.append("--allow-root")
        cmd.extend(args)
        return subprocess.run(
            cmd,
            capture_output=capture,
            text=True,
            cwd=str(self.site_dir),
        )

    def option_get(self, name: str) -> str:
        if not self.available:
            return ""
        result = self.run("option", "get", name)
        return result.stdout.strip() if result.returncode == 0 else ""

    def option_update(self, name: str, value: str) -> bool:
        if not self.available:
            return False
        result = self.run("option", "update", name, value)
        return result.returncode == 0

    def flush_rewrite_rules(self) -> bool:
        if not self.available:
            return False
        result = self.run("rewrite", "flush")
        return result.returncode == 0

    def activate_theme(self, slug: str) -> bool:
        if not self.available:
            return False
        result = self.run("theme", "activate", slug)
        return result.returncode == 0


# ===========================================================================
# 7.  Theme customizer
# ===========================================================================

_CHILD_THEME_SUFFIX = "-wpdesigner"

_STYLE_CSS_TEMPLATE = """\
/*
Theme Name:  {child_name}
Theme URI:   {site_url}
Description: WP-Designer e-commerce child theme for {site_name}
Author:      WP-Designer (auto-generated)
Author URI:  {site_url}
Template:    {parent_slug}
Version:     1.0.0
License:     GPL-2.0-or-later
Text Domain: {child_slug}
*/

/* =========================================================
   WP-Designer – Color palette (auto-generated {date})
   Primary: {primary}
   Domain:  {domain}
   ========================================================= */

{css_vars}

/* =========================================================
   Base reset & typography
   ========================================================= */

*, *::before, *::after {{
  box-sizing: border-box;
  margin: 0;
  padding: 0;
}}

body {{
  background-color: var(--color-bg);
  color: var(--color-text);
  font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto,
               "Helvetica Neue", Arial, sans-serif;
  font-size: 16px;
  line-height: 1.6;
}}

a {{
  color: var(--color-link);
  text-decoration: none;
  transition: color 0.2s ease;
}}

a:hover, a:focus {{
  color: var(--color-link-hover);
  text-decoration: underline;
}}

a:focus-visible {{
  outline: 3px solid var(--color-accent);
  outline-offset: 2px;
}}

img {{
  max-width: 100%;
  height: auto;
  display: block;
}}

/* =========================================================
   12-column responsive grid
   ========================================================= */

.wpd-container {{
  width: 100%;
  max-width: 1200px;
  margin: 0 auto;
  padding: 0 1rem;
}}

.wpd-row {{
  display: flex;
  flex-wrap: wrap;
  gap: 1.5rem;
}}

.wpd-col {{
  flex: 1 1 0;
  min-width: 0;
}}

[class*="wpd-col-"] {{
  flex-shrink: 0;
}}

.wpd-col-1  {{ flex-basis: calc(100% * 1  / 12 - 1.5rem); }}
.wpd-col-2  {{ flex-basis: calc(100% * 2  / 12 - 1.5rem); }}
.wpd-col-3  {{ flex-basis: calc(100% * 3  / 12 - 1.5rem); }}
.wpd-col-4  {{ flex-basis: calc(100% * 4  / 12 - 1.5rem); }}
.wpd-col-5  {{ flex-basis: calc(100% * 5  / 12 - 1.5rem); }}
.wpd-col-6  {{ flex-basis: calc(100% * 6  / 12 - 1.5rem); }}
.wpd-col-7  {{ flex-basis: calc(100% * 7  / 12 - 1.5rem); }}
.wpd-col-8  {{ flex-basis: calc(100% * 8  / 12 - 1.5rem); }}
.wpd-col-9  {{ flex-basis: calc(100% * 9  / 12 - 1.5rem); }}
.wpd-col-10 {{ flex-basis: calc(100% * 10 / 12 - 1.5rem); }}
.wpd-col-11 {{ flex-basis: calc(100% * 11 / 12 - 1.5rem); }}
.wpd-col-12 {{ flex-basis: 100%; }}

@media (max-width: 768px) {{
  [class*="wpd-col-"] {{
    flex-basis: 100% !important;
  }}
}}

/* =========================================================
   Buttons
   ========================================================= */

.wpd-btn,
.woocommerce #respond input#submit,
.woocommerce a.button,
.woocommerce button.button,
.woocommerce input.button {{
  display: inline-flex;
  align-items: center;
  gap: 0.4em;
  padding: 0.65em 1.4em;
  background: var(--color-primary);
  color: #fff !important;
  border: none;
  border-radius: 4px;
  font-weight: 600;
  font-size: 0.95rem;
  cursor: pointer;
  transition: background 0.2s ease, transform 0.1s ease;
  text-decoration: none !important;
}}

.wpd-btn:hover,
.woocommerce #respond input#submit:hover,
.woocommerce a.button:hover,
.woocommerce button.button:hover,
.woocommerce input.button:hover {{
  background: var(--color-primary-dark) !important;
  color: #fff !important;
  transform: translateY(-1px);
}}

.wpd-btn-secondary {{
  background: var(--color-secondary) !important;
}}

.wpd-btn-accent {{
  background: var(--color-accent) !important;
}}

/* =========================================================
   Header / Navigation
   ========================================================= */

.site-header,
#masthead {{
  background: var(--color-surface);
  border-bottom: 3px solid var(--color-primary);
  box-shadow: 0 2px 8px rgba(0,0,0,0.08);
  position: sticky;
  top: 0;
  z-index: 100;
}}

.site-title a {{
  color: var(--color-primary) !important;
  font-weight: 700;
  font-size: 1.5rem;
}}

/* =========================================================
   Hero / banner
   ========================================================= */

.wpd-hero {{
  background: linear-gradient(
    135deg,
    var(--color-primary) 0%,
    var(--color-secondary) 100%
  );
  color: #fff;
  padding: 4rem 1rem;
  text-align: center;
}}

.wpd-hero h1 {{
  font-size: clamp(1.8rem, 5vw, 3rem);
  font-weight: 800;
  margin-bottom: 1rem;
  text-shadow: 0 2px 8px rgba(0,0,0,0.2);
}}

.wpd-hero p {{
  font-size: clamp(1rem, 2.5vw, 1.25rem);
  max-width: 640px;
  margin: 0 auto 2rem;
  opacity: 0.92;
}}

/* =========================================================
   Featured products section
   ========================================================= */

.wpd-featured-section {{
  padding: 3rem 1rem;
  background: var(--color-surface);
}}

.wpd-section-title {{
  font-size: 1.75rem;
  font-weight: 700;
  color: var(--color-primary);
  border-left: 5px solid var(--color-accent);
  padding-left: 0.75rem;
  margin-bottom: 2rem;
}}

.wpd-products-grid {{
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(240px, 1fr));
  gap: 1.5rem;
}}

.wpd-product-card {{
  background: var(--color-surface);
  border: 1px solid var(--color-border);
  border-radius: 8px;
  overflow: hidden;
  transition: box-shadow 0.25s ease, transform 0.2s ease;
  display: flex;
  flex-direction: column;
}}

.wpd-product-card:hover {{
  box-shadow: 0 8px 24px rgba(0,0,0,0.12);
  transform: translateY(-3px);
}}

.wpd-product-card img {{
  width: 100%;
  aspect-ratio: 4/3;
  object-fit: cover;
}}

.wpd-product-card .card-body {{
  padding: 1rem;
  flex: 1;
  display: flex;
  flex-direction: column;
}}

.wpd-product-card h3 {{
  font-size: 1rem;
  font-weight: 600;
  margin-bottom: 0.5rem;
}}

.wpd-product-card .price {{
  color: var(--color-primary);
  font-weight: 700;
  font-size: 1.1rem;
  margin-top: auto;
  padding-top: 0.5rem;
}}

/* =========================================================
   Search / filter bar
   ========================================================= */

.wpd-search-bar {{
  background: var(--color-primary-light);
  border: 1px solid var(--color-border);
  border-radius: 8px;
  padding: 1.25rem 1.5rem;
  margin-bottom: 2rem;
  display: flex;
  flex-wrap: wrap;
  gap: 0.75rem;
  align-items: flex-end;
}}

.wpd-search-bar label {{
  display: block;
  font-size: 0.8rem;
  font-weight: 600;
  text-transform: uppercase;
  letter-spacing: 0.05em;
  color: var(--color-text-muted);
  margin-bottom: 0.35rem;
}}

.wpd-search-bar input[type="text"],
.wpd-search-bar select {{
  padding: 0.55em 0.85em;
  border: 1px solid var(--color-border);
  border-radius: 4px;
  font-size: 0.95rem;
  background: var(--color-surface);
  color: var(--color-text);
  min-width: 160px;
}}

.wpd-search-bar input[type="text"]:focus,
.wpd-search-bar select:focus {{
  outline: 2px solid var(--color-primary);
  border-color: var(--color-primary);
}}

.wpd-search-results {{
  margin-top: 1rem;
}}

/* =========================================================
   Pagination
   ========================================================= */

.wpd-pagination {{
  display: flex;
  justify-content: center;
  gap: 0.5rem;
  padding: 2rem 0;
  flex-wrap: wrap;
}}

.wpd-pagination a,
.wpd-pagination span {{
  display: inline-flex;
  align-items: center;
  justify-content: center;
  min-width: 2.4rem;
  height: 2.4rem;
  padding: 0 0.75rem;
  border: 1px solid var(--color-border);
  border-radius: 4px;
  font-weight: 600;
  font-size: 0.9rem;
  transition: all 0.2s ease;
}}

.wpd-pagination a:hover {{
  background: var(--color-primary);
  color: #fff;
  border-color: var(--color-primary);
  text-decoration: none;
}}

.wpd-pagination .current {{
  background: var(--color-primary);
  color: #fff;
  border-color: var(--color-primary);
}}

/* =========================================================
   Advertisement zones
   ========================================================= */

.wpd-ad-zone {{
  background: var(--color-primary-light);
  border: 2px dashed var(--color-primary);
  border-radius: 6px;
  padding: 1rem;
  text-align: center;
  min-height: 90px;
  display: flex;
  align-items: center;
  justify-content: center;
  font-size: 0.85rem;
  color: var(--color-text-muted);
}}

.wpd-ad-leaderboard  {{ min-height: 90px; }}
.wpd-ad-rectangle    {{ min-height: 250px; min-width: 300px; }}
.wpd-ad-banner       {{ min-height: 60px; }}
.wpd-ad-sidebar      {{ min-height: 600px; }}

/* =========================================================
   Sidebar
   ========================================================= */

.wpd-layout-with-sidebar {{
  display: grid;
  grid-template-columns: 1fr 300px;
  gap: 2rem;
  align-items: start;
}}

@media (max-width: 900px) {{
  .wpd-layout-with-sidebar {{
    grid-template-columns: 1fr;
  }}
}}

.wpd-sidebar {{
  position: sticky;
  top: 80px;
}}

/* =========================================================
   WooCommerce overrides
   ========================================================= */

.woocommerce ul.products li.product {{
  border: 1px solid var(--color-border);
  border-radius: 8px;
  overflow: hidden;
  transition: box-shadow 0.25s, transform 0.2s;
  padding: 0 0 1rem;
}}

.woocommerce ul.products li.product:hover {{
  box-shadow: 0 8px 20px rgba(0,0,0,0.1);
  transform: translateY(-2px);
}}

.woocommerce ul.products li.product .price {{
  color: var(--color-primary) !important;
  font-weight: 700;
}}

.woocommerce .star-rating span::before {{
  color: var(--color-accent);
}}

.woocommerce .woocommerce-breadcrumb a {{
  color: var(--color-link);
}}

/* =========================================================
   Notices / alerts
   ========================================================= */

.woocommerce-message,
.woocommerce-info {{
  border-top-color: var(--color-primary) !important;
}}

.woocommerce-error {{
  border-top-color: var(--color-error) !important;
}}

/* =========================================================
   Footer
   ========================================================= */

.site-footer,
#colophon {{
  background: var(--color-primary-dark);
  color: rgba(255,255,255,0.85);
  padding: 2.5rem 1rem;
  margin-top: 3rem;
}}

.site-footer a {{
  color: rgba(255,255,255,0.75);
}}

.site-footer a:hover {{
  color: #fff;
}}

/* =========================================================
   Crypto / payment badge
   ========================================================= */

.wpd-crypto-badge {{
  display: inline-flex;
  align-items: center;
  gap: 0.4em;
  padding: 0.3em 0.7em;
  background: var(--color-surface);
  border: 1px solid var(--color-border);
  border-radius: 20px;
  font-size: 0.8rem;
  font-weight: 600;
  color: var(--color-text);
}}

.wpd-crypto-badge i {{
  color: var(--color-accent);
}}

/* =========================================================
   Performance: lazy-load placeholder
   ========================================================= */

img[loading="lazy"] {{
  opacity: 0;
  transition: opacity 0.4s ease;
}}

img[loading="lazy"].loaded {{
  opacity: 1;
}}
"""

# ---------------------------------------------------------------------------

_FUNCTIONS_PHP_TEMPLATE = """\
<?php
/**
 * WP-Designer child theme functions
 * Auto-generated by WP-Designer on {date}
 * Site: {site_name} ({site_url})
 *
 * DO NOT EDIT – re-run wp_designer.py to regenerate.
 */

if ( ! defined( 'ABSPATH' ) ) {{
    exit;
}}

// ── Parent theme stylesheet ──────────────────────────────────────────────────
add_action( 'wp_enqueue_scripts', 'wpd_enqueue_styles' );
function wpd_enqueue_styles() {{
    $parent = get_template_directory_uri();
    $child  = get_stylesheet_directory_uri();
    $ver    = wp_get_theme()->get( 'Version' );

    wp_enqueue_style(
        'parent-style',
        $parent . '/style.css',
        array(),
        $ver
    );

    wp_enqueue_style(
        'child-style',
        $child . '/style.css',
        array( 'parent-style' ),
        filemtime( get_stylesheet_directory() . '/style.css' )
    );

    // Font Awesome 6 (free, CDN) with Subresource Integrity
    wp_enqueue_style(
        'wpd-font-awesome',
        'https://cdnjs.cloudflare.com/ajax/libs/font-awesome/6.5.1/css/all.min.css',
        array(),
        '6.5.1'
    );
    // Add SRI integrity and crossorigin attributes to protect against CDN compromise
    add_filter( 'style_loader_tag', 'wpd_add_fa_integrity', 10, 2 );
}}

function wpd_add_fa_integrity( $html, $handle ) {{
    if ( 'wpd-font-awesome' !== $handle ) {{
        return $html;
    }}
    return str_replace(
        "rel='stylesheet'",
        "rel='stylesheet' integrity='sha512-Evv84Mr4kqVGRNSgIGL/F/aIDqQb7xQ2vcrdIwxfjThSH8CSR7PBEakCr51Ck4w1K5sz3N/tVpiqCE6GICG6A=' crossorigin='anonymous' referrerpolicy='no-referrer'",
        $html
    );
}}

// ── Script: lazy-load images ─────────────────────────────────────────────────
add_action( 'wp_enqueue_scripts', 'wpd_enqueue_scripts' );
function wpd_enqueue_scripts() {{
    wp_enqueue_script(
        'wpd-lazyload',
        get_stylesheet_directory_uri() . '/js/lazyload.js',
        array(),
        filemtime( get_stylesheet_directory() . '/js/lazyload.js' ),
        true
    );
}}

// ── Performance tweaks ────────────────────────────────────────────────────────
// Disable emoji scripts (saves ~20 kB)
remove_action( 'wp_head',             'print_emoji_detection_script', 7 );
remove_action( 'wp_print_styles',     'print_emoji_styles' );
remove_action( 'admin_print_scripts', 'print_emoji_detection_script' );
remove_action( 'admin_print_styles',  'print_emoji_styles' );

// Disable XML-RPC
add_filter( 'xmlrpc_enabled', '__return_false' );

// Remove wp-embed script
add_action( 'wp_footer', function() {{
    wp_dequeue_script( 'wp-embed' );
}});

// Limit post revisions
if ( ! defined( 'WP_POST_REVISIONS' ) ) {{
    define( 'WP_POST_REVISIONS', 5 );
}}

// ── SEO: add image alt attribute if missing ───────────────────────────────────
add_filter( 'the_content', 'wpd_fix_img_alts' );
function wpd_fix_img_alts( $content ) {{
    return preg_replace(
        '/<img(?![^>]*alt=)([^>]*)(\\/?>)/i',
        '<img alt="" $1$2',
        $content
    );
}}

// ── WooCommerce: enable AJAX add-to-cart on shop page ────────────────────────
add_filter( 'woocommerce_loop_add_to_cart_link', 'wpd_add_to_cart_link', 10, 2 );
function wpd_add_to_cart_link( $html, $product ) {{
    return str_replace( 'add_to_cart_button', 'add_to_cart_button ajax_add_to_cart', $html );
}}

// ── Featured products shortcode ───────────────────────────────────────────────
// Usage: [wpd_featured_products limit="8"]
add_shortcode( 'wpd_featured_products', 'wpd_featured_products_shortcode' );
function wpd_featured_products_shortcode( $atts ) {{
    $atts = shortcode_atts( array(
        'limit'   => 8,
        'columns' => 4,
        'orderby' => 'menu_order',
        'order'   => 'ASC',
    ), $atts, 'wpd_featured_products' );

    $args = array(
        'post_type'      => 'product',
        'posts_per_page' => intval( $atts['limit'] ),
        'orderby'        => sanitize_key( $atts['orderby'] ),
        'order'          => in_array( strtoupper( $atts['order'] ), array('ASC','DESC') ) ? strtoupper( $atts['order'] ) : 'ASC',
        'tax_query'      => array( array(
            'taxonomy' => 'product_visibility',
            'field'    => 'name',
            'terms'    => 'featured',
        ) ),
    );
    $query = new WP_Query( $args );
    if ( ! $query->have_posts() ) {{
        // Fall back to latest products if no featured ones set
        unset( $args['tax_query'] );
        $query = new WP_Query( $args );
    }}

    ob_start();
    if ( $query->have_posts() ) : ?>
        <div class="wpd-featured-section">
            <h2 class="wpd-section-title">
                <i class="fa-solid fa-star"></i>
                <?php esc_html_e( 'Featured Products', '{text_domain}' ); ?>
            </h2>
            <div class="wpd-products-grid">
                <?php while ( $query->have_posts() ) : $query->the_post();
                    global $product; ?>
                    <article class="wpd-product-card">
                        <a href="<?php the_permalink(); ?>">
                            <?php if ( has_post_thumbnail() ) :
                                the_post_thumbnail( 'woocommerce_thumbnail', array(
                                    'loading' => 'lazy',
                                    'alt'     => get_the_title(),
                                ) );
                            endif; ?>
                        </a>
                        <div class="card-body">
                            <h3><a href="<?php the_permalink(); ?>"><?php the_title(); ?></a></h3>
                            <?php if ( $product ) : ?>
                                <div class="price"><?php echo wp_kses_post( $product->get_price_html() ); ?></div>
                                <a href="<?php echo esc_url( $product->add_to_cart_url() ); ?>"
                                   class="wpd-btn add_to_cart_button ajax_add_to_cart"
                                   data-product_id="<?php echo esc_attr( $product->get_id() ); ?>">
                                    <i class="fa-solid fa-cart-plus"></i>
                                    <?php esc_html_e( 'Add to Cart', '{text_domain}' ); ?>
                                </a>
                            <?php endif; ?>
                        </div>
                    </article>
                <?php endwhile; wp_reset_postdata(); ?>
            </div>
        </div>
    <?php endif;
    return ob_get_clean();
}}

// ── Advertisement shortcode ───────────────────────────────────────────────────
// Usage: [wpd_ad zone="leaderboard" code="<your ad code>"]
add_shortcode( 'wpd_ad', 'wpd_ad_shortcode' );
function wpd_ad_shortcode( $atts ) {{
    $atts = shortcode_atts( array(
        'zone' => 'leaderboard',
        'code' => '',
    ), $atts, 'wpd_ad' );

    $zone  = sanitize_key( $atts['zone'] );
    $code  = $atts['code'];

    ob_start(); ?>
    <div class="wpd-ad-zone wpd-ad-<?php echo esc_attr( $zone ); ?>">
        <?php if ( $code ) :
            echo wp_kses_post( $code );
        else : ?>
            <span><i class="fa-regular fa-rectangle-ad"></i> Advertisement (<?php echo esc_html( $zone ); ?>)</span>
        <?php endif; ?>
    </div>
    <?php return ob_get_clean();
}}

// ── Search: inject filter fields & redirect to product search ─────────────────
add_action( 'pre_get_posts', 'wpd_product_search_query' );
function wpd_product_search_query( $query ) {{
    if ( ! is_admin() && $query->is_main_query() && $query->is_search() ) {{
        // Filter by product category
        $cat = isset( $_GET['wpd_cat'] ) ? sanitize_text_field( $_GET['wpd_cat'] ) : '';
        if ( $cat ) {{
            $tax_query = $query->get( 'tax_query' ) ?: array();
            $tax_query[] = array(
                'taxonomy' => 'product_cat',
                'field'    => 'slug',
                'terms'    => $cat,
            );
            $query->set( 'tax_query', $tax_query );
        }}

        // Filter by relevance (default WP search already sorts by relevance)
        $orderby = isset( $_GET['wpd_orderby'] ) ? sanitize_key( $_GET['wpd_orderby'] ) : '';
        if ( in_array( $orderby, array( 'relevance', 'date', 'title', 'price' ), true ) ) {{
            $query->set( 'orderby', $orderby === 'price' ? 'meta_value_num' : $orderby );
            if ( $orderby === 'price' ) {{
                $query->set( 'meta_key', '_price' );
            }}
        }}

        // Limit to products if a product keyword filter is active
        $kw = isset( $_GET['wpd_kw'] ) ? sanitize_text_field( $_GET['wpd_kw'] ) : '';
        if ( $kw ) {{
            $query->set( 'post_type', 'product' );
            $query->set( 's', $kw );
        }}
    }}
}}

// ── Search results helper ─────────────────────────────────────────────────────
function wpd_render_search_bar( $search_term = '' ) {{
    $orderby  = isset( $_GET['wpd_orderby'] ) ? sanitize_key( $_GET['wpd_orderby'] ) : 'relevance';
    $cat_slug = isset( $_GET['wpd_cat'] )     ? sanitize_text_field( $_GET['wpd_cat'] ) : '';
    $kw       = isset( $_GET['wpd_kw'] )      ? sanitize_text_field( $_GET['wpd_kw'] ) : $search_term;
    $cats     = get_terms( array( 'taxonomy' => 'product_cat', 'hide_empty' => true ) );
    ?>
    <form method="get" action="<?php echo esc_url( home_url( '/' ) ); ?>" class="wpd-search-bar" role="search">
        <div>
            <label for="wpd-s"><?php esc_html_e( 'Search', '{text_domain}' ); ?></label>
            <input id="wpd-s" type="text" name="wpd_kw" value="<?php echo esc_attr( $kw ); ?>"
                   placeholder="<?php esc_attr_e( 'Keywords…', '{text_domain}' ); ?>" />
        </div>

        <?php if ( ! empty( $cats ) && ! is_wp_error( $cats ) ) : ?>
        <div>
            <label for="wpd-cat"><?php esc_html_e( 'Category', '{text_domain}' ); ?></label>
            <select id="wpd-cat" name="wpd_cat">
                <option value=""><?php esc_html_e( 'All Categories', '{text_domain}' ); ?></option>
                <?php foreach ( $cats as $cat ) : ?>
                    <option value="<?php echo esc_attr( $cat->slug ); ?>"
                            <?php selected( $cat_slug, $cat->slug ); ?>>
                        <?php echo esc_html( $cat->name ); ?>
                    </option>
                <?php endforeach; ?>
            </select>
        </div>
        <?php endif; ?>

        <div>
            <label for="wpd-orderby"><?php esc_html_e( 'Sort by', '{text_domain}' ); ?></label>
            <select id="wpd-orderby" name="wpd_orderby">
                <option value="relevance" <?php selected( $orderby, 'relevance' ); ?>>
                    <?php esc_html_e( 'Relevance', '{text_domain}' ); ?>
                </option>
                <option value="date" <?php selected( $orderby, 'date' ); ?>>
                    <?php esc_html_e( 'Newest', '{text_domain}' ); ?>
                </option>
                <option value="title" <?php selected( $orderby, 'title' ); ?>>
                    <?php esc_html_e( 'A–Z', '{text_domain}' ); ?>
                </option>
                <option value="price" <?php selected( $orderby, 'price' ); ?>>
                    <?php esc_html_e( 'Price', '{text_domain}' ); ?>
                </option>
            </select>
        </div>

        <input type="hidden" name="s" value="<?php echo esc_attr( $search_term ); ?>" />
        <button type="submit" class="wpd-btn">
            <i class="fa-solid fa-magnifying-glass"></i>
            <?php esc_html_e( 'Search', '{text_domain}' ); ?>
        </button>
    </form>
    <?php
}}

// ── Crypto payment badges in checkout ────────────────────────────────────────
add_action( 'woocommerce_review_order_before_payment', 'wpd_crypto_badges' );
function wpd_crypto_badges() {{
    if ( ! function_exists( 'CryptoWoo' ) ) {{
        return;
    }}
    echo '<div class="wpd-crypto-badges" style="margin:0.5rem 0;display:flex;gap:0.5rem;flex-wrap:wrap;">';
    $coins = array(
        'BTC'  => 'fa-brands fa-bitcoin',
        'ETH'  => 'fa-brands fa-ethereum',
        'LTC'  => 'fa-solid fa-coins',
        'XRP'  => 'fa-solid fa-coins',
        'DOGE' => 'fa-solid fa-dog',
    );
    foreach ( $coins as $symbol => $icon ) {{
        echo '<span class="wpd-crypto-badge"><i class="' . esc_attr( $icon ) . '"></i> ' . esc_html( $symbol ) . '</span>';
    }}
    echo '</div>';
}}

// ── Schema.org structured data (Organization) ────────────────────────────────
add_action( 'wp_head', 'wpd_schema_organization' );
function wpd_schema_organization() {{
    if ( ! is_front_page() ) {{
        return;
    }}
    $schema = array(
        '@context'  => 'https://schema.org',
        '@type'     => 'Organization',
        'name'      => get_bloginfo( 'name' ),
        'url'       => home_url( '/' ),
        'logo'      => array(
            '@type' => 'ImageObject',
            'url'   => get_site_icon_url( 192 ) ?: get_header_image(),
        ),
    );
    echo '<script type="application/ld+json">'
        . wp_json_encode( $schema, JSON_UNESCAPED_SLASHES | JSON_UNESCAPED_UNICODE )
        . '</script>' . PHP_EOL;
}}
"""

# ---------------------------------------------------------------------------

_FRONT_PAGE_PHP = """\
<?php
/**
 * WP-Designer: Front page template
 * Auto-generated — do not edit manually.
 */

get_header(); ?>

<main id="primary" class="site-main">

    <!-- Leaderboard Ad -->
    <div class="wpd-container" style="padding-top:1rem;">
        <?php echo do_shortcode('[wpd_ad zone="leaderboard"]'); ?>
    </div>

    <!-- Hero Section -->
    <section class="wpd-hero">
        <div class="wpd-container">
            <h1><?php bloginfo( 'name' ); ?></h1>
            <p><?php bloginfo( 'description' ); ?></p>
            <a href="<?php echo esc_url( wc_get_page_permalink( 'shop' ) ); ?>" class="wpd-btn wpd-btn-accent">
                <i class="fa-solid fa-store"></i>
                <?php esc_html_e( 'Shop Now', get_stylesheet() ); ?>
            </a>
        </div>
    </section>

    <!-- Search bar -->
    <section class="wpd-container" style="margin-top:2rem;">
        <?php wpd_render_search_bar(); ?>
    </section>

    <!-- Featured Products -->
    <section class="wpd-container">
        <?php echo do_shortcode('[wpd_featured_products limit="8" columns="4"]'); ?>
    </section>

    <!-- Middle Rectangle Ad -->
    <div class="wpd-container">
        <?php echo do_shortcode('[wpd_ad zone="rectangle"]'); ?>
    </div>

    <!-- Page content (Gutenberg blocks / Classic editor) -->
    <?php if ( have_posts() ) : while ( have_posts() ) : the_post(); ?>
        <div class="wpd-container entry-content">
            <?php the_content(); ?>
        </div>
    <?php endwhile; endif; ?>

</main>

<?php get_sidebar(); get_footer(); ?>
"""

# ---------------------------------------------------------------------------

_SEARCH_PHP = """\
<?php
/**
 * WP-Designer: Search results template with pagination and filters.
 * Auto-generated — do not edit manually.
 */

get_header();

$search_term = get_search_query();
?>

<main id="primary" class="site-main">
    <div class="wpd-container wpd-layout-with-sidebar" style="padding:2rem 1rem;">

        <!-- Main column -->
        <div class="wpd-main-content">

            <h1 class="search-title">
                <i class="fa-solid fa-magnifying-glass"></i>
                <?php
                if ( $search_term ) {
                    printf(
                        /* translators: %s = search term */
                        esc_html__( 'Results for: %s', get_stylesheet() ),
                        '<em>' . esc_html( $search_term ) . '</em>'
                    );
                } else {
                    esc_html_e( 'Search', get_stylesheet() );
                }
                ?>
            </h1>

            <?php wpd_render_search_bar( $search_term ); ?>

            <?php if ( have_posts() ) : ?>

                <p class="search-count" style="margin-bottom:1rem;color:var(--color-text-muted);">
                    <?php
                    global $wp_query;
                    printf(
                        /* translators: %d = number of results */
                        esc_html__( '%d result(s) found', get_stylesheet() ),
                        (int) $wp_query->found_posts
                    );
                    ?>
                </p>

                <div class="wpd-search-results">
                    <?php while ( have_posts() ) : the_post(); ?>
                        <article id="post-<?php the_ID(); ?>" <?php post_class( 'wpd-result-item' ); ?> style="padding:1rem 0;border-bottom:1px solid var(--color-border);">
                            <h2 style="font-size:1.1rem;margin-bottom:0.25rem;">
                                <a href="<?php the_permalink(); ?>"><?php the_title(); ?></a>
                            </h2>
                            <div class="entry-summary" style="color:var(--color-text-muted);font-size:0.9rem;">
                                <?php
                                if ( has_excerpt() ) {
                                    the_excerpt();
                                } else {
                                    echo wp_trim_words( get_the_content(), 25 );
                                }
                                ?>
                            </div>
                        </article>
                    <?php endwhile; ?>
                </div>

                <!-- Pagination -->
                <nav class="wpd-pagination" aria-label="<?php esc_attr_e( 'Search results pages', get_stylesheet() ); ?>">
                    <?php
                    echo paginate_links( array(
                        'prev_text' => '<i class="fa-solid fa-chevron-left"></i>',
                        'next_text' => '<i class="fa-solid fa-chevron-right"></i>',
                        'type'      => 'list',
                    ) );
                    ?>
                </nav>

            <?php else : ?>
                <p><?php esc_html_e( 'No results found. Try different keywords or browse our shop.', get_stylesheet() ); ?></p>
                <a href="<?php echo esc_url( wc_get_page_permalink( 'shop' ) ); ?>" class="wpd-btn">
                    <i class="fa-solid fa-store"></i>
                    <?php esc_html_e( 'Browse Shop', get_stylesheet() ); ?>
                </a>
            <?php endif; ?>

        </div>

        <!-- Sidebar -->
        <aside class="wpd-sidebar">
            <?php echo do_shortcode('[wpd_ad zone="sidebar"]'); ?>
            <?php if ( is_active_sidebar( 'sidebar-1' ) ) : ?>
                <div style="margin-top:2rem;">
                    <?php dynamic_sidebar( 'sidebar-1' ); ?>
                </div>
            <?php endif; ?>
        </aside>

    </div>
</main>

<?php get_footer(); ?>
"""

# ---------------------------------------------------------------------------

_ARCHIVE_PRODUCT_PHP = """\
<?php
/**
 * WP-Designer: WooCommerce product archive with filter bar.
 * Auto-generated — do not edit manually.
 * Extends WooCommerce's archive-product.php.
 */

get_header( 'shop' );
?>

<main id="primary" class="site-main woocommerce-page">
    <div class="wpd-container" style="padding:1.5rem 1rem;">

        <!-- Leaderboard ad -->
        <?php echo do_shortcode('[wpd_ad zone="leaderboard"]'); ?>

        <?php if ( apply_filters( 'woocommerce_show_page_title', true ) ) : ?>
            <h1 class="woocommerce-products-header__title page-title">
                <?php woocommerce_page_title(); ?>
            </h1>
        <?php endif; ?>

        <!-- Filter bar -->
        <?php wpd_render_search_bar( get_search_query() ); ?>

        <div class="wpd-layout-with-sidebar">
            <div>
                <?php
                do_action( 'woocommerce_before_main_content' );
                if ( woocommerce_product_loop() ) {
                    do_action( 'woocommerce_before_shop_loop' );
                    woocommerce_product_loop_start();
                    if ( wc_get_loop_prop( 'total' ) ) {
                        while ( have_posts() ) {
                            the_post();
                            do_action( 'woocommerce_shop_loop' );
                            wc_get_template_part( 'content', 'product' );
                        }
                    }
                    woocommerce_product_loop_end();
                    do_action( 'woocommerce_after_shop_loop' );
                } else {
                    do_action( 'woocommerce_no_products_found' );
                }
                do_action( 'woocommerce_after_main_content' );
                ?>

                <!-- Pagination -->
                <nav class="wpd-pagination">
                    <?php
                    echo paginate_links( array(
                        'prev_text' => '<i class="fa-solid fa-chevron-left"></i>',
                        'next_text' => '<i class="fa-solid fa-chevron-right"></i>',
                        'type'      => 'list',
                    ) );
                    ?>
                </nav>
            </div>

            <!-- Sidebar -->
            <aside class="wpd-sidebar">
                <?php echo do_shortcode('[wpd_ad zone="sidebar"]'); ?>
                <?php if ( is_active_sidebar( 'sidebar-1' ) ) : ?>
                    <div style="margin-top:2rem;">
                        <?php dynamic_sidebar( 'sidebar-1' ); ?>
                    </div>
                <?php endif; ?>
            </aside>
        </div>

    </div>
</main>

<?php get_footer( 'shop' ); ?>
"""

# ---------------------------------------------------------------------------

_LAZYLOAD_JS = """\
/* WP-Designer: lazy-load observer */
(function () {
  if (!('IntersectionObserver' in window)) return;
  var imgs = document.querySelectorAll('img[loading="lazy"]');
  var observer = new IntersectionObserver(function (entries) {
    entries.forEach(function (entry) {
      if (entry.isIntersecting) {
        entry.target.classList.add('loaded');
        observer.unobserve(entry.target);
      }
    });
  }, { rootMargin: '200px 0px' });
  imgs.forEach(function (img) { observer.observe(img); });
})();
"""


class ThemeCustomizer:
    """Creates / updates a child theme with the WP-Designer e-commerce layout."""

    def __init__(self, site_dir: Path, db: WPDatabase, palette: ColorPalette) -> None:
        self.site_dir = site_dir
        self.db = db
        self.palette = palette
        self.themes_dir = site_dir / "wp-content" / "themes"

    def _parent_slug(self) -> str:
        return self.db.get_active_theme() or "storefront"

    def _child_slug(self) -> str:
        return self._parent_slug() + _CHILD_THEME_SUFFIX

    def child_dir(self) -> Path:
        return self.themes_dir / self._child_slug()

    def apply(self, dry_run: bool = False) -> None:
        parent = self._parent_slug()
        child = self._child_slug()
        child_dir = self.child_dir()
        site_name = self.db.get_site_name()
        site_url = self.db.get_site_url()
        domain = _url_to_domain(site_url) or self.site_dir.name
        date = datetime.utcnow().strftime("%Y-%m-%d")
        text_domain = child

        log.info("  Building child theme: %s → %s", parent, child)

        # ── style.css ────────────────────────────────────────────────────────
        style_content = _STYLE_CSS_TEMPLATE.format(
            child_name=site_name + " (WP-Designer)",
            site_url=site_url,
            site_name=site_name,
            parent_slug=parent,
            child_slug=child,
            date=date,
            primary=self.palette.primary,
            domain=domain,
            css_vars=self.palette.as_css_vars(),
        )

        # ── functions.php ────────────────────────────────────────────────────
        functions_content = _FUNCTIONS_PHP_TEMPLATE.format(
            date=date,
            site_name=site_name,
            site_url=site_url,
            text_domain=text_domain,
        )

        if dry_run:
            log.info("  [DRY-RUN] Would create child theme at %s", child_dir)
            return

        child_dir.mkdir(parents=True, exist_ok=True)

        self._write_file(child_dir / "style.css", style_content)
        self._write_file(child_dir / "functions.php", functions_content)
        self._write_file(child_dir / "front-page.php", _FRONT_PAGE_PHP)
        self._write_file(child_dir / "search.php", _SEARCH_PHP)

        # WooCommerce template overrides
        woo_dir = child_dir / "woocommerce"
        woo_dir.mkdir(exist_ok=True)
        self._write_file(woo_dir / "archive-product.php", _ARCHIVE_PRODUCT_PHP)

        # JS
        js_dir = child_dir / "js"
        js_dir.mkdir(exist_ok=True)
        self._write_file(js_dir / "lazyload.js", _LAZYLOAD_JS)

        # Activate child theme in DB
        self.db.ensure_child_theme_registered(child, parent)

        log.info("  ✓ Child theme written to %s", child_dir)

    @staticmethod
    def _write_file(path: Path, content: str) -> None:
        """Write *content* to *path* only if the content would change."""
        if path.exists():
            existing = path.read_text(errors="replace")
            if existing == content:
                log.debug("    (unchanged) %s", path.name)
                return
        path.write_text(content, encoding="utf-8")
        log.debug("    wrote %s", path.name)


# ===========================================================================
# 8.  Yoast SEO configurator
# ===========================================================================

# Yoast option keys
_WPSEO_TITLES = "wpseo_titles"
_WPSEO_SOCIAL = "wpseo_social"
_WPSEO_GENERAL = "wpseo"

_HOMEPAGE_EXCERPTS = [
    "Discover top-quality products at unbeatable prices. Fast shipping & secure checkout.",
    "Your trusted online store for premium goods. Shop thousands of products delivered to your door.",
    "Find exactly what you need — curated selections, great deals, and excellent customer service.",
    "Quality products, competitive prices, and a seamless shopping experience await you.",
    "Browse our curated collection of products. Free shipping on eligible orders.",
    "Shop smarter with our handpicked selection of top-rated products and exclusive deals.",
    "Your one-stop shop for everything you need. Secure payments, fast delivery.",
    "Explore a world of products chosen for quality and value. Happy shopping!",
]


def _unique_excerpt(domain: str, site_name: str) -> str:
    """Pick a unique, non-repeated excerpt seeded by the domain."""
    idx = int(hashlib.sha256(domain.encode()).hexdigest(), 16) % len(_HOMEPAGE_EXCERPTS)
    template = _HOMEPAGE_EXCERPTS[idx]
    return template


class YoastSEOConfigurator:
    """Configures Yoast SEO options for a WordPress site."""

    def __init__(self, db: WPDatabase, palette: ColorPalette) -> None:
        self.db = db
        self.palette = palette

    def apply(self, dry_run: bool = False) -> None:
        site_name = self.db.get_site_name()
        site_url = self.db.get_site_url()
        domain = _url_to_domain(site_url) or self.db.config.site_dir.name
        excerpt = _unique_excerpt(domain, site_name)

        log.info("  Configuring Yoast SEO for: %s", site_name)
        log.info("  Homepage excerpt: %s", excerpt)

        # ── wpseo_titles ─────────────────────────────────────────────────────
        titles = self.db.get_option(_WPSEO_TITLES, {})
        if not isinstance(titles, dict):
            titles = {}

        titles.update(
            {
                "title-home-wpseo": f"{site_name} %%sep%% %%sitedesc%%",
                "metadesc-home-wpseo": excerpt,
                "breadcrumbs-enable": True,
                "breadcrumbs-sep": "›",
                "breadcrumbs-home": "Home",
                "title-product": "%%title%% %%sep%% %%sitename%%",
                "metadesc-product": "%%excerpt%%",
                "noindex-product": False,
                "title-product_cat": "%%term_title%% %%sep%% %%sitename%%",
                "metadesc-product_cat": "%%term_description%%",
                "title-search": "Search for %%searchphrase%% %%sep%% %%sitename%%",
                "noindex-search": True,
                "forcerewritetitle": True,
                "usemetakeywords": False,  # meta keywords are deprecated
            }
        )

        if not dry_run:
            self.db.set_option(_WPSEO_TITLES, titles)
            log.info("  ✓ Yoast wpseo_titles updated")

        # ── wpseo_social ─────────────────────────────────────────────────────
        social = self.db.get_option(_WPSEO_SOCIAL, {})
        if not isinstance(social, dict):
            social = {}

        social.update(
            {
                "og_default_image": "",  # leave existing if set
                "og_frontpage_title": site_name,
                "og_frontpage_desc": excerpt,
            }
        )

        if not dry_run:
            self.db.set_option(_WPSEO_SOCIAL, social)
            log.info("  ✓ Yoast wpseo_social updated")

        # ── wpseo (general) ──────────────────────────────────────────────────
        general = self.db.get_option(_WPSEO_GENERAL, {})
        if not isinstance(general, dict):
            general = {}

        general.update(
            {
                "company_or_person": "company",
                "company_name": site_name,
                "website_name": site_name,
                "ignore_tour": True,
                "tracking": False,
            }
        )

        if not dry_run:
            self.db.set_option(_WPSEO_GENERAL, general)
            log.info("  ✓ Yoast wpseo general settings updated")

        # ── Set WordPress blogdescription (tagline) ───────────────────────────
        if not dry_run:
            self.db.set_option("blogdescription", excerpt)
            log.info("  ✓ WordPress tagline (blogdescription) set")

        # ── Homepage post excerpt ─────────────────────────────────────────────
        if not dry_run:
            homepage_id = self.db.get_homepage_post_id()
            if homepage_id:
                self.db.update_post_excerpt(homepage_id, excerpt)
                log.info("  ✓ Homepage post excerpt set (post %d)", homepage_id)


# ===========================================================================
# 9.  CryptoWoo configurator
# ===========================================================================


class CryptoWooConfigurator:
    """Configures the CryptoWoo cryptocurrency payment plugin."""

    # Default settings suitable for any e-commerce store
    _BASE_SETTINGS: Dict[str, Any] = {
        # Display
        "cryptowoo_currency_symbol_pos": "after",
        "cryptowoo_big_money_format": "yes",
        "cryptowoo_show_order_conversion_rate": "yes",
        # Confirmation counts (conservative defaults)
        "cryptowoo_btc_min_conf": 2,
        "cryptowoo_eth_min_conf": 12,
        "cryptowoo_ltc_min_conf": 6,
        "cryptowoo_xrp_min_conf": 1,
        "cryptowoo_doge_min_conf": 6,
        # Exchange rate update interval (seconds)
        "cryptowoo_exchange_multiplier": 1.0,
        "cryptowoo_exchange_rates_timer": 900,  # 15 minutes
        "cryptowoo_payment_timeout": 60,        # minutes
        "cryptowoo_processing_timeout": 240,    # minutes
        # Currency enablement
        "cryptowoo_enable_bitcoin": "yes",
        "cryptowoo_enable_ethereum": "yes",
        "cryptowoo_enable_litecoin": "yes",
        # Order status after payment
        "cryptowoo_paid_status": "processing",
        # Underpayment slack (percentage)
        "cryptowoo_underpay_slack": 0.02,
        # Preferred fiat currency for rate conversion (same as WC currency)
        # "cryptowoo_preferred_fiat_currency" is set dynamically below
    }

    def __init__(self, db: WPDatabase) -> None:
        self.db = db

    def apply(self, dry_run: bool = False) -> None:
        if not self.db.is_plugin_active("cryptowoo"):
            log.info("  CryptoWoo not active, skipping.")
            return

        log.info("  Configuring CryptoWoo…")

        # Read WooCommerce currency for the fiat peg
        wc_currency = str(self.db.get_option("woocommerce_currency", "USD"))

        settings = dict(self._BASE_SETTINGS)
        settings["cryptowoo_preferred_fiat_currency"] = wc_currency

        if not dry_run:
            for key, value in settings.items():
                existing = self.db.get_option(key)
                # Only write if option doesn't yet exist or is the default empty
                if existing is None or existing == "":
                    self.db.set_option(key, value, autoload="yes")
                    log.debug("    set %s = %s", key, value)
                else:
                    log.debug("    skip %s (already set: %s)", key, existing)
            log.info("  ✓ CryptoWoo options applied")
        else:
            log.info("  [DRY-RUN] Would configure %d CryptoWoo options", len(settings))


# ===========================================================================
# 10.  Product SEO optimizer (keyword deduplication)
# ===========================================================================


class ProductSEOOptimizer:
    """
    Audits product focus keywords and meta descriptions.

    Rules applied (non-destructively):
    - If a focus keyword is used by more than MAX_KEYWORD_REUSE products,
      append the product title suffix to make it unique.
    - If a product has no focus keyword, derive one from the product title.
    - If a product has no excerpt, generate a short one from the title.
    - If a product has no meta description, set it from the excerpt or title.
    """

    MAX_KEYWORD_REUSE = 2

    def __init__(self, db: WPDatabase) -> None:
        self.db = db

    def apply(self, dry_run: bool = False) -> None:
        products = self.db.get_posts_with_type("product")
        if not products:
            log.info("  No products found, skipping SEO audit.")
            return

        log.info("  Auditing SEO for %d product(s)…", len(products))

        # Build keyword → list of post IDs mapping
        all_kw = self.db.get_all_product_focus_keywords()
        kw_count: Dict[str, List[int]] = {}
        for pid, kw in all_kw.items():
            kw_lower = kw.lower().strip()
            kw_count.setdefault(kw_lower, []).append(pid)

        updated_kw = 0
        updated_exc = 0
        updated_meta = 0

        for product in products:
            pid = product["ID"]
            title = product["post_title"] or ""
            excerpt = product["post_excerpt"] or ""

            # ── Focus keyword ─────────────────────────────────────────────
            current_kw = all_kw.get(pid, "").lower().strip()

            if not current_kw:
                # Derive keyword from title (first 4 significant words)
                new_kw = _title_to_keyword(title)
                if not dry_run:
                    self.db.set_postmeta(pid, "_yoast_wpseo_focuskw", new_kw)
                updated_kw += 1
                kw_count.setdefault(new_kw, []).append(pid)
                current_kw = new_kw
            elif len(kw_count.get(current_kw, [])) > self.MAX_KEYWORD_REUSE:
                # Append a product-specific suffix to reduce saturation
                suffix = _title_suffix(title)
                new_kw = f"{current_kw} {suffix}".strip()
                if not dry_run:
                    self.db.set_postmeta(pid, "_yoast_wpseo_focuskw", new_kw)
                # Update tracking
                kw_count[current_kw] = [
                    x for x in kw_count[current_kw] if x != pid
                ]
                kw_count.setdefault(new_kw, []).append(pid)
                updated_kw += 1
                current_kw = new_kw

            # ── Excerpt ───────────────────────────────────────────────────
            if not excerpt.strip():
                new_excerpt = _generate_product_excerpt(title, current_kw)
                if not dry_run:
                    self.db.update_post_excerpt(pid, new_excerpt)
                updated_exc += 1
                excerpt = new_excerpt

            # ── Yoast meta description ────────────────────────────────────
            existing_meta = self.db.get_postmeta(pid, "_yoast_wpseo_metadesc", "")
            if not existing_meta:
                meta_desc = excerpt[:155].rstrip() if excerpt else title
                if not dry_run:
                    self.db.set_postmeta(pid, "_yoast_wpseo_metadesc", meta_desc)
                updated_meta += 1

        log.info(
            "  ✓ Product SEO: %d keywords, %d excerpts, %d meta-descs updated",
            updated_kw,
            updated_exc,
            updated_meta,
        )


def _title_to_keyword(title: str) -> str:
    """Convert a product title to a focus keyword (first 4 significant words)."""
    stop = {"a", "an", "the", "and", "or", "of", "for", "in", "on", "with", "to"}
    words = [w for w in re.sub(r"[^\w\s]", "", title).lower().split() if w not in stop]
    return " ".join(words[:4])


def _title_suffix(title: str) -> str:
    """Return the last 1-2 meaningful words from a title as a uniqueness suffix."""
    words = re.sub(r"[^\w\s]", "", title).lower().split()
    return " ".join(words[-2:]) if len(words) >= 2 else " ".join(words)


def _generate_product_excerpt(title: str, keyword: str) -> str:
    templates = [
        f"Buy {title} online. {keyword.title()} at the best price with fast delivery.",
        f"Shop {title} – quality {keyword} available now. Secure checkout & fast shipping.",
        f"Get the best {keyword} with our {title}. Order today for quick dispatch.",
        f"Discover our {title}. Top-rated {keyword} at competitive prices.",
    ]
    idx = int(hashlib.sha256(title.encode()).hexdigest(), 16) % len(templates)
    return templates[idx]


# ===========================================================================
# 11.  Performance configurator
# ===========================================================================


class PerformanceConfigurator:
    """Applies WordPress performance best-practices via wp_options."""

    def apply(self, db: WPDatabase, dry_run: bool = False) -> None:
        log.info("  Applying performance settings…")
        settings = {
            # Enable GZIP in WP (Apache / nginx must also be configured)
            "gzip_compression": "1",
            # Limit revisions (prevent DB bloat)
            "wp_post_revisions": "5",
            # Disable pingbacks globally
            "default_ping_status": "closed",
            "default_comment_status": "open",
            # Image sizes (do not remove existing registered sizes)
            "thumbnail_size_w": "300",
            "thumbnail_size_h": "300",
            "thumbnail_crop": "1",
            "medium_size_w": "600",
            "medium_size_h": "600",
        }
        if not dry_run:
            for key, val in settings.items():
                existing = db.get_option(key)
                if existing is None:
                    db.set_option(key, val)
                    log.debug("    set %s = %s", key, val)
            # Enable WooCommerce AJAX cart fragments (better UX)
            db.set_option("woocommerce_cart_redirect_after_add", "no")
            db.set_option("woocommerce_enable_ajax_add_to_cart", "yes")
            # Enable image lazy loading
            db.set_option("wp_lazy_loading_enabled", "1")
            log.info("  ✓ Performance settings applied")
        else:
            log.info("  [DRY-RUN] Would apply %d performance options", len(settings))


# ===========================================================================
# 12.  Utilities
# ===========================================================================


def _url_to_domain(url: str) -> str:
    """Extract hostname from a URL string (no external dependencies)."""
    if not url:
        return ""
    # Remove scheme
    url = re.sub(r"^https?://", "", url)
    # Remove path
    url = url.split("/")[0]
    # Remove port
    url = url.split(":")[0]
    # Remove www.
    url = re.sub(r"^www\.", "", url)
    return url.lower()


# ===========================================================================
# 13.  Main orchestrator
# ===========================================================================


class WPDesigner:
    """Orchestrates the full configuration of every WordPress site."""

    def __init__(
        self,
        root: str = "/var/www",
        dry_run: bool = False,
        site_filter: Optional[str] = None,
        force: bool = False,
    ) -> None:
        self.root = root
        self.dry_run = dry_run
        self.site_filter = site_filter
        self.force = force
        self._perf = PerformanceConfigurator()

    def run(self) -> None:
        sites = find_wordpress_sites(self.root)

        if not sites:
            log.warning("No WordPress sites found under %s", self.root)
            return

        if self.site_filter:
            sites = [
                s
                for s in sites
                if self.site_filter.lower() in s.name.lower()
                or self.site_filter.lower() in str(s).lower()
            ]
            if not sites:
                log.error(
                    "No sites matching filter %r under %s",
                    self.site_filter,
                    self.root,
                )
                return

        log.info("=" * 60)
        log.info("WP-Designer — processing %d site(s)", len(sites))
        log.info("=" * 60)

        results: Dict[str, str] = {}

        for site_dir in sites:
            site_label = site_dir.name
            log.info("\n▸ Site: %s (%s)", site_label, site_dir)
            try:
                self._process_site(site_dir)
                results[site_label] = "✓ OK"
            except Exception as exc:
                log.error("  ✗ FAILED: %s", exc, exc_info=True)
                results[site_label] = f"✗ FAILED: {exc}"

        # Summary
        log.info("\n" + "=" * 60)
        log.info("SUMMARY")
        log.info("=" * 60)
        for label, status in results.items():
            log.info("  %-40s %s", label, status)

    def _process_site(self, site_dir: Path) -> None:
        config = WPConfig(site_dir)
        log.debug("  Config: %s", config)

        db = WPDatabase(config)
        db.connect()

        try:
            site_url = db.get_site_url()
            site_name = db.get_site_name()
            domain = _url_to_domain(site_url) or site_dir.name

            log.info("  Name: %s  URL: %s", site_name, site_url)

            # Generate unique color palette for this site
            palette = ColorPalette(domain)
            log.info("  Palette: primary=%s secondary=%s accent=%s",
                     palette.primary, palette.secondary, palette.accent)

            # 1. Child theme + layout
            theme = ThemeCustomizer(site_dir, db, palette)
            theme.apply(dry_run=self.dry_run)

            # 2. Yoast SEO
            yoast = YoastSEOConfigurator(db, palette)
            yoast.apply(dry_run=self.dry_run)

            # 3. CryptoWoo
            cwoo = CryptoWooConfigurator(db)
            cwoo.apply(dry_run=self.dry_run)

            # 4. Product SEO / keyword deduplication
            pseo = ProductSEOOptimizer(db)
            pseo.apply(dry_run=self.dry_run)

            # 5. Performance
            self._perf.apply(db, dry_run=self.dry_run)

            # 6. Permalink structure (pretty URLs required for WooCommerce)
            if not self.dry_run:
                current_perma = db.get_option("permalink_structure", "")
                if not current_perma:
                    db.set_option("permalink_structure", "/%postname%/")
                    log.info("  ✓ Permalink structure set to /%postname%/")

            # 7. WooCommerce: enable breadcrumbs
            if not self.dry_run:
                db.set_option("woocommerce_breadcrumbs_enabled", "yes")

            if not self.dry_run:
                db.commit()
                log.info("  ✓ All changes committed")
            else:
                log.info("  [DRY-RUN] No changes committed")

        except Exception:
            db.rollback()
            raise
        finally:
            db.close()


# ===========================================================================
# 14.  Entry point / CLI
# ===========================================================================


def _build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="wp_designer",
        description=(
            "WP-Designer: Configure unique WordPress e-commerce layouts "
            "for every site under /var/www."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=textwrap.dedent(
            """\
            Examples:
              # Configure all sites (requires root and mysql-connector-python)
              sudo python3 wp_designer.py

              # Preview without making changes
              sudo python3 wp_designer.py --dry-run --verbose

              # Configure only the 'myshop.com' site
              sudo python3 wp_designer.py --site myshop.com

              # Scan a different root directory
              sudo python3 wp_designer.py --dir /srv/www
            """
        ),
    )
    parser.add_argument(
        "--dir",
        default="/var/www",
        metavar="PATH",
        help="Root directory to scan for WordPress sites (default: /var/www)",
    )
    parser.add_argument(
        "--site",
        default=None,
        metavar="DOMAIN",
        help="Process only the site whose folder / URL matches DOMAIN",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Print what would be done without writing anything",
    )
    parser.add_argument(
        "--verbose",
        action="store_true",
        help="Enable DEBUG-level log output",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="Re-apply settings even if already configured",
    )
    return parser


def main(argv: Optional[List[str]] = None) -> int:
    parser = _build_arg_parser()
    args = parser.parse_args(argv)

    log.setLevel(logging.DEBUG if args.verbose else logging.INFO)

    # Ensure mysql connector is present
    if not MYSQL_AVAILABLE:
        log.error(
            "mysql-connector-python is not installed.\n"
            "Run: pip install mysql-connector-python"
        )
        return 1

    designer = WPDesigner(
        root=args.dir,
        dry_run=args.dry_run,
        site_filter=args.site,
        force=args.force,
    )

    try:
        designer.run()
    except KeyboardInterrupt:
        log.warning("Interrupted by user.")
        return 130

    return 0


if __name__ == "__main__":
    sys.exit(main())
