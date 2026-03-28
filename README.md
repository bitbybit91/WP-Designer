# WP-Designer

**Automatic WordPress E-Commerce Layout & SEO Configurator**

A single Python script that discovers every WordPress site under `/var/www` on an Ubuntu VPS and non-destructively configures a production-ready, unique e-commerce layout for each one.

---

## Features

| Area | What it does |
|---|---|
| **Color palette** | Generates a unique, accessible HSL palette per domain (primary, secondary, accent, backgrounds, text) |
| **Child theme** | Creates / updates a child theme with CSS custom-properties, responsive 12-col grid, and WooCommerce overrides |
| **Font Awesome 6** | Enqueued via CDN in the child theme's `functions.php` |
| **Homepage** | `front-page.php` with hero section, featured-products grid, and search bar |
| **Search** | `search.php` with pagination and filter controls (relevance, category, keyword) |
| **Shop archive** | `archive-product.php` with sidebar filter bar and paginated grid |
| **Advertisement zones** | `[wpd_ad zone="leaderboard|rectangle|sidebar"]` shortcode ready for any ad network |
| **Yoast SEO** | Unique homepage meta description, Open Graph tags, breadcrumbs, product/category title templates |
| **CryptoWoo** | Configures BTC/ETH/LTC payment settings, confirmation counts, and timeout values |
| **Product keywords** | Deduplicates Yoast focus keywords, fills missing excerpts and meta descriptions |
| **Performance** | Disables emoji scripts, limits revisions, enables lazy-loading, AJAX cart |
| **Responsive** | Mobile-first CSS with media-query breakpoints |
| **Safety** | Never deletes posts, pages, products, or existing settings; idempotent (safe to re-run) |

---

## Requirements

- Python 3.8+
- Ubuntu VPS with WordPress sites under `/var/www`
- MySQL access (credentials read from each site's `wp-config.php`)
- `mysql-connector-python` Python package (version ≥ 8.0.0)

```bash
pip install mysql-connector-python
```

---

## Usage

```bash
# Configure all sites found under /var/www
sudo python3 wp_designer.py

# Preview changes without writing anything
sudo python3 wp_designer.py --dry-run --verbose

# Process only one specific site (matched by folder name or domain)
sudo python3 wp_designer.py --site myshop.com

# Scan a different root directory
sudo python3 wp_designer.py --dir /srv/www
```

### Options

| Flag | Default | Description |
|---|---|---|
| `--dir PATH` | `/var/www` | Root directory to scan for WordPress installations |
| `--site DOMAIN` | *(all)* | Limit processing to sites matching this domain/folder name |
| `--dry-run` | off | Print what would happen without making any changes |
| `--verbose` | off | Enable DEBUG-level logging |
| `--force` | off | Re-apply settings even if already configured |

---

## What gets created per site

```
wp-content/themes/<parent>-wpdesigner/
├── style.css              ← Child theme declaration + full CSS (palette, grid, components)
├── functions.php          ← Enqueue FA6, performance tweaks, shortcodes, search filters
├── front-page.php         ← Homepage: hero + featured products + search bar
├── search.php             ← Search results with pagination and filter controls
├── js/
│   └── lazyload.js        ← IntersectionObserver lazy-loader
└── woocommerce/
    └── archive-product.php ← Shop grid with sidebar filter bar
```

WordPress / WooCommerce options written to the database:

- Yoast `wpseo_titles`, `wpseo_social`, `wpseo` (general)
- `blogdescription` (site tagline)
- CryptoWoo payment settings (only if plugin is active)
- Product postmeta: `_yoast_wpseo_focuskw`, `_yoast_wpseo_metadesc`, `post_excerpt`
- Performance & WooCommerce options

---

## Shortcodes

After running the script the following shortcodes are available in every site:

```
[wpd_featured_products limit="8" columns="4"]
[wpd_ad zone="leaderboard"]
[wpd_ad zone="rectangle"]
[wpd_ad zone="sidebar" code="<script>...your ad network code...</script>"]
```

---

## Safety guarantees

- **No deletions** – the script only inserts or updates; it never deletes posts, pages, products, terms, or plugin settings.
- **Idempotent** – running the script twice produces the same result; existing values are preserved unless they are empty.
- **Per-site rollback** – each site is processed in a DB transaction; if anything fails, that site's changes are rolled back and processing continues with the next site.
- **Dry-run mode** – use `--dry-run` to inspect all planned changes before committing.
