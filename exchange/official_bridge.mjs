// The build substitutes this import with the pinned official source entry.
import { OkxRestClient } from "OFFICIAL_REST_CLIENT";
import readline from "node:readline";

const demo = process.env.CQS_DEMO === "1";
const apiKey = process.env.CQS_KEY || undefined;
const secretKey = process.env.CQS_SECRET || undefined;
const passphrase = process.env.CQS_PASSPHRASE || undefined;
const baseUrl = process.env.CQS_BASE_URL || "https://www.okx.com";
if (!["https://www.okx.com", "https://eea.okx.com", "https://us.okx.com", "https://tr.okx.com"].includes(baseUrl)) throw Error("SITE_NOT_ALLOWED");
const client = new OkxRestClient({apiKey, secretKey, passphrase,
  hasAuth: Boolean(apiKey && secretKey && passphrase), profile: "cqs-isolated",
  baseUrl, timeoutMs: 15000, modules: [], readOnly: process.env.CQS_WRITES !== "1",
  demo, site: ({"https://www.okx.com":"global", "https://eea.okx.com":"eea", "https://us.okx.com":"us", "https://tr.okx.com":"tr"})[baseUrl], sourceTag: "", proxyUrl: process.env.CQS_PROXY || undefined,
  verbose: false});
const reads = new Set([
  "public/time", "public/instruments", "public/funding-rate", "public/mark-price", "public/position-tiers",
  "market/books", "market/ticker", "market/candles", "market/history-candles",
  "market/history-mark-price-candles", "public/funding-rate-history", "public/open-interest",
  "account/config", "account/balance", "account/positions", "account/bills", "account/positions-history",
  "account/trade-fee", "account/leverage-info", "trade/order", "trade/order-algo", "trade/fills",
  "trade/orders-algo-pending", "trade/orders-pending", "trade/orders-history", "trade/fills-history"]);
const writes = new Set(["trade/order", "trade/cancel-order", "trade/cancel-algos", "account/set-leverage"]);
async function main() {
for await (const line of readline.createInterface({input: process.stdin, crlfDelay: Infinity})) {
  let q;
  try {
    q = JSON.parse(line);
    if (q.method !== "GET" && q.method !== "POST") throw Error("METHOD_NOT_ALLOWED");
    const publicRequest = q.endpoint.startsWith("public/") || q.endpoint.startsWith("market/");
    if (q.method === "GET" && !reads.has(q.endpoint)) throw Error("ENDPOINT_NOT_ALLOWED");
    if (!publicRequest && !(apiKey && secretKey && passphrase)) throw Error("EXPLICIT_CREDENTIALS_REQUIRED");
    if (q.method === "POST") {
      if (!demo || process.env.CQS_WRITES !== "1" || !writes.has(q.endpoint)) throw Error("WRITE_NOT_ALLOWED");
      if (q.endpoint === "account/set-leverage" && (q.body.mgnMode !== "isolated" || !(Number(q.body.lever) >= 1 && Number(q.body.lever) <= 100))) throw Error("LEVERAGE_CONTRACT_INVALID");
      if (q.endpoint === "trade/order") {
        const b = q.body;
        if (b.tdMode !== "isolated" || b.posSide !== "net" || !b.clOrdId) throw Error("ORDER_CONTRACT_INVALID");
        if (b.reduceOnly !== true && !(b.ordType === "fok" && b.attachAlgoOrds?.length === 1 && q.expTime)) throw Error("ENTRY_PROTECTION_REQUIRED");
      }
    }
    const result = await client.request({method: q.method, path: "/api/v5/" + q.endpoint,
      auth: publicRequest ? "public" : "private", query: q.query, body: q.body,
      simulatedTrading: demo, retryOnNetworkError: false,
      extraHeaders: q.expTime ? {expTime: String(q.expTime)} : undefined,
      rateLimit: {key: q.endpoint, capacity: 1, refillPerSecond: 2}});
    console.log(JSON.stringify({id: q.id, ok: true, response: result.raw}));
  } catch (e) {
    // Never forward vendor messages/headers/credentials or raw error bodies.
    const kind = ["AuthenticationError", "NetworkError", "RateLimitError", "OkxApiError", "ConfigError"].includes(e.type) ? e.type : "PROTOCOL_REJECTED";
    const code = /^\d{3,6}$/.test(e.code || "") ? e.code : null;
    console.log(JSON.stringify({id: q?.id, ok: false, kind, code}));
  }
}
}
main().catch(() => process.exit(1));
