// Amazon search driven through the debug Chrome.
// Policy: navigate via the homepage search box (direct /s?k= URLs get blocked),
// keep a generous gap between searches, and stop if a captcha appears.
import { CDP, sleep, fetchJSON } from './cdp.mjs';
import { log } from './config.mjs';
import { claimTab, releaseTab } from './browser.mjs';

const AMAZON_HOME = 'https://www.amazon.com/';

export const sleep2 = sleep;

async function waitComplete(cdp, ms = 30000) {
  const end = Date.now() + ms;
  while (Date.now() < end) {
    await sleep(400);
    try { if (await cdp.eval(`document.readyState === 'complete'`)) return true; } catch {}
  }
  return false;
}

const isBlocked = (text) => /Sorry! Something went wrong|Enter the characters you see|not a robot|Robot Check/i.test(String(text || '').slice(0, 4000));

// Scrape the current search-results page.
const SCRAPE_JS = `(() => {
  const items = [...document.querySelectorAll('div[data-component-type="s-search-result"]')];
  const out = [];
  for (const el of items) {
    const asin = el.getAttribute('data-asin') || '';
    if (!asin) continue;
    const h2 = el.querySelector('h2');
    const title = (h2 ? h2.textContent : '').trim();
    if (!title) continue;
    const linkEl = el.querySelector('a.a-link-normal[href*="/dp/"]') || el.querySelector('a[href*="/dp/"]');
    const imgEl = el.querySelector('img.s-image');
    let href = linkEl ? linkEl.href : '';
    if (!href) href = location.origin + '/dp/' + asin;
    href = href.split('/ref=')[0].split('?')[0];
    const price = ((el.querySelector('.a-price .a-offscreen') || {}).textContent || '').trim()
      || ((el.querySelector('.a-price-whole') || {}).textContent || '').trim();
    const ratingEl = el.querySelector('.a-icon-alt');
    const rating = ((ratingEl || {}).textContent || '').trim();
    const reviewsEl = el.querySelector('[aria-label*="ratings"] span, .s-underline-text');
    const reviews = ((reviewsEl || {}).textContent || '').trim();
    const sponsored = /Sponsored/i.test(el.textContent) || !!el.querySelector('.s-sponsored-label-info-icon');
    out.push({ asin, title, href, img: imgEl ? imgEl.src : '', price, rating, reviews, sponsored });
  }
  return out;
})()`;

// Search one keyword and return up to `limit` raw results.
export async function searchAmazon(cdp, keyword, { limit = 12 } = {}) {
  const results = { keyword, items: [], blocked: false, count: 0 };

  // Always start from the homepage — the search box is what the anti-bot layer tolerates.
  await cdp.send('Page.navigate', { url: AMAZON_HOME });
  await waitComplete(cdp, 35000);
  await sleep(1800 + Math.random() * 1200);

  const head = await cdp.eval(`document.body ? document.body.innerText.slice(0, 1500) : ''`).catch(() => '');
  if (isBlocked(head)) { results.blocked = true; return results; }

  const typed = await cdp.eval(`(() => {
    const box = document.querySelector('#twotabsearchtextbox');
    if (!box) return false;
    box.focus();
    box.value = ${JSON.stringify(keyword)};
    box.dispatchEvent(new Event('input', { bubbles: true }));
    box.dispatchEvent(new Event('change', { bubbles: true }));
    const btn = document.querySelector('#nav-search-submit-button');
    if (btn) { btn.click(); return true; }
    if (box.form) { box.form.submit(); return true; }
    return false;
  })()`).catch(() => false);

  if (!typed) { results.blocked = true; return results; }

  await waitComplete(cdp, 35000);
  await sleep(2200 + Math.random() * 1500);

  const body = await cdp.eval(`document.body ? document.body.innerText.slice(0, 3000) : ''`).catch(() => '');
  if (isBlocked(body)) { results.blocked = true; return results; }

  const items = await cdp.eval(SCRAPE_JS).catch(() => []);
  results.items = (items || []).slice(0, limit);
  results.count = results.items.length;
  return results;
}

// Read the real breadcrumb category from a product detail page.
// Amazon renders it as `#wayfinding-breadcrumbs_feature_div a.a-link-normal`.
const BREADCRUMB_JS = `(() => {
  const box = document.querySelector('#wayfinding-breadcrumbs_feature_div, #wayfinding-breadcrumbs_container');
  if (!box) return { found: false, path: [], leaf: '' };
  const links = [...box.querySelectorAll('a.a-link-normal, a')]
    .map((a) => (a.textContent || '').trim())
    .filter(Boolean);
  // strip the separator-only nodes some layouts include
  const parts = links.filter((t) => t && !/^[\\s|>›]+$/.test(t));
  return { found: parts.length > 0, path: parts, leaf: parts.length ? parts[parts.length - 1] : '' };
})()`;

// Open a product page by ASIN and return its breadcrumb category path.
export async function fetchCategory(cdp, asin, { settleMs = 1600 } = {}) {
  const url = `https://www.amazon.com/dp/${asin}`;
  await cdp.send('Page.navigate', { url });
  await waitComplete(cdp, 30000);
  await sleep(settleMs + Math.random() * 700);

  const check = await cdp.eval(`(() => {
    const body = document.body ? document.body.innerText.slice(0, 2500) : '';
    return {
      blocked: /Enter the characters you see|Sorry! Something went wrong|not a robot/i.test(body),
      hasProduct: !!document.querySelector('#wayfinding-breadcrumbs_feature_div, #wayfinding-breadcrumbs_container, #productTitle'),
      title: (document.querySelector('#productTitle') || {}).textContent || '',
      body: body.slice(0, 200),
    };
  })()`).catch(() => null);

  if (!check) return { found: false, asin, path: [], leaf: '', error: '页面读取失败' };
  if (check.blocked) return { blocked: true, asin };
  if (!check.hasProduct) {
    return { found: false, asin, path: [], leaf: '', error: '不是商品页', body: check.body };
  }

  const r = await cdp.eval(BREADCRUMB_JS).catch(() => null);
  if (!r?.found) return { found: false, asin, path: [], leaf: '', error: '无面包屑' };
  return { found: true, asin, path: r.path, leaf: r.leaf, url };
}

// Fetch breadcrumb categories for a batch of ASINs in one tab, paced.
export async function fetchCategories(cfg, asins, { onProgress = () => {}, gapMs = 4000 } = {}) {
  const tab = await fetchJSON(`${cfg.baseUrl}/json/new?${encodeURIComponent('about:blank')}`, { method: 'PUT' })
    .catch(() => fetchJSON(`${cfg.baseUrl}/json/new?${encodeURIComponent('about:blank')}`));
  claimTab(tab.id, 'amazon');
  const cdp = await CDP.connect(tab.webSocketDebuggerUrl);
  await cdp.send('Page.enable');
  await cdp.send('Runtime.enable');

  const out = new Map();
  try {
    for (let i = 0; i < asins.length; i++) {
      const asin = asins[i];
      onProgress({ phase: 'category', index: i + 1, total: asins.length, asin });
      try {
        const r = await fetchCategory(cdp, asin);
        out.set(asin, r);
        if (r.blocked) {
          log(`Amazon 拦截了类目抓取（${asin}），停止`);
          break;
        }
      } catch (e) {
        out.set(asin, { found: false, asin, error: String(e.message || e) });
      }
      if (i < asins.length - 1) await sleep(gapMs + Math.random() * 2000);
    }
  } finally {
    try { await fetchJSON(`${cfg.baseUrl}/json/close/${tab.id}`); } catch {}
    releaseTab(tab.id);
    cdp.close();
  }
  return out;
}

const LISTING_JS = `(() => {
  const text = (s) => (document.querySelector(s)?.textContent || '').trim();
  const bullets = [...document.querySelectorAll('#feature-bullets li span.a-list-item')]
    .map(x => x.innerText.trim()).filter(Boolean).slice(0, 7);
  const description = text('#productDescription');
  const title = text('#productTitle');
  const brand = text('#bylineInfo').replace(/^Visit the /i, '').replace(/ Store$/i, '').trim();
  const price = text('.a-price .a-offscreen') || text('#priceblock_ourprice') || text('#priceblock_dealprice');
  const rating = text('#averageCustomerReviews .a-icon-alt');
  const reviews = text('#acrCustomerReviewText');
  const image = document.querySelector('#landingImage')?.src || '';
  return {title,brand,price,rating,reviews,image,bullets,description};
})()`;

// 抓单个 Amazon 商品详情 Listing；与 SellerSprite 节流队列分离。
export async function fetchAmazonListing(cfg, asin) {
  const tab = await fetchJSON(`${cfg.baseUrl}/json/new?${encodeURIComponent('about:blank')}`, { method: 'PUT' })
    .catch(() => fetchJSON(`${cfg.baseUrl}/json/new?${encodeURIComponent('about:blank')}`));
  claimTab(tab.id, 'amazon');
  const cdp = await CDP.connect(tab.webSocketDebuggerUrl);
  await cdp.send('Page.enable');
  await cdp.send('Runtime.enable');
  try {
    await cdp.send('Page.navigate', { url: `https://www.amazon.com/dp/${encodeURIComponent(asin)}` });
    await sleep(6500 + Math.random() * 2500);
    const body = await cdp.eval(`document.body?.innerText?.slice(0,2500)||''`).catch(() => '');
    if (/robot check|enter the characters|sorry! something went wrong/i.test(body)) {
      const e = new Error('Amazon 详情页要求人工验证，Listing 抓取已停止');
      e.amazonBlocked = true;
      throw e;
    }
    const data = await cdp.eval(LISTING_JS);
    if (!data?.title) throw new Error('Amazon 详情页尚未加载出商品标题');
    return { asin, ...data, fetched_at: new Date().toISOString() };
  } finally {
    try { await fetchJSON(`${cfg.baseUrl}/json/close/${tab.id}`); } catch {}
    releaseTab(tab.id);
    cdp.close();
  }
}
export async function searchMany(cfg, keywords, { onProgress = () => {}, gapMs = 12000, shouldStop = () => false } = {}) {
  const tab = await fetchJSON(`${cfg.baseUrl}/json/new?${encodeURIComponent('about:blank')}`, { method: 'PUT' })
    .catch(() => fetchJSON(`${cfg.baseUrl}/json/new?${encodeURIComponent('about:blank')}`));
  claimTab(tab.id, 'amazon');
  const cdp = await CDP.connect(tab.webSocketDebuggerUrl);
  await cdp.send('Page.enable');
  await cdp.send('Runtime.enable');

  const out = [];
  try {
    for (let i = 0; i < keywords.length; i++) {
      // 用户停止该阶段：不再发新的搜索请求，已拿到的结果照常返回。
      if (shouldStop()) { onProgress({ phase: 'stopped', index: i, total: keywords.length }); break; }
      const kw = keywords[i];
      onProgress({ phase: 'searching', index: i + 1, total: keywords.length, keyword: kw });
      try {
        const r = await searchAmazon(cdp, kw);
        out.push(r);
        if (r.blocked) {
          log(`Amazon 拦截了「${kw}」，停止后续搜索`);
          onProgress({ phase: 'blocked', keyword: kw, index: i + 1, total: keywords.length });
          break;
        }
      } catch (e) {
        out.push({ keyword: kw, items: [], blocked: false, error: String(e.message || e) });
      }
      if (i < keywords.length - 1) {
        const wait = gapMs + Math.floor(Math.random() * 6000);
        onProgress({ phase: 'waiting', index: i + 1, total: keywords.length, wait });
        // 等待期间也响应停止：分片睡，最多 1.5 秒就能退出
        const end = Date.now() + wait;
        while (Date.now() < end && !shouldStop()) await sleep(Math.min(1500, end - Date.now()));
      }
    }
  } finally {
    try { await fetchJSON(`${cfg.baseUrl}/json/close/${tab.id}`); } catch {}
    releaseTab(tab.id);
    cdp.close();
  }
  return out;
}
