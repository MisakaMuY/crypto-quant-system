import fs from "node:fs";
import path from "node:path";
import {createRequire} from "node:module";
import {createHash} from "node:crypto";
const [root, destination] = process.argv.slice(2);
if (!root || !destination) throw Error("Specify official snapshot and output folder");
const require = createRequire(path.join(path.resolve(root), "package.json"));
const {build} = require("esbuild");
const source = fs.readFileSync(new URL("../exchange/official_bridge.mjs", import.meta.url), "utf8")
  .replace('"OFFICIAL_REST_CLIENT"', JSON.stringify(path.join(path.resolve(root), "packages/core/src/client/rest-client.ts")));
fs.mkdirSync(destination, {recursive: true});
const result = await build({stdin: {contents: source, resolveDir: path.resolve(root), loader: "js"},
  absWorkingDir: path.resolve(root),
  outfile: path.join(destination, "official_runtime.cjs"), bundle: true, platform: "node", format: "cjs",
  metafile: true, sourcemap: false, logLevel: "warning"});
const hash = raw => createHash("sha256").update(raw).digest("hex");
const sources = {};
const licenses = new Map();
for (const name of Object.keys(result.metafile.inputs)) {
  if (name === "<stdin>") continue;
  const full = path.isAbsolute(name) ? name : path.resolve(root, name);
  if (fs.existsSync(full)) sources[path.relative(root, full)] = hash(fs.readFileSync(full));
  if (full.includes("node_modules")) {
    let dir = path.dirname(full);
    while (dir.startsWith(path.resolve(root)) && !fs.existsSync(path.join(dir,"package.json"))) dir = path.dirname(dir);
    if (fs.existsSync(path.join(dir,"package.json"))) {
      const pkg = JSON.parse(fs.readFileSync(path.join(dir,"package.json")));
      const texts = fs.readdirSync(dir).filter(n=>/^(license|licence|copying|notice)(\.|$)/i.test(n) && fs.statSync(path.join(dir,n)).isFile());
      licenses.set(pkg.name, `${pkg.name}@${pkg.version} [${pkg.license || "see upstream"}]\n` + texts.map(n=>fs.readFileSync(path.join(dir,n),"utf8")).join("\n"));
    }
  }
}
fs.copyFileSync(path.join(root,"LICENSE"), path.join(destination,"OKX-LICENSE.txt"));
fs.writeFileSync(path.join(destination,"THIRD-PARTY-NOTICES.txt"), [...licenses.values()].join("\n\n-----\n\n"));
fs.writeFileSync(path.join(destination,"SourceLock.json"), JSON.stringify({
  upstream: "https://github.com/okx/agent-trade-kit", version: JSON.parse(fs.readFileSync(path.join(root,"package.json"))).version,
  artifact_sha256: hash(fs.readFileSync(path.join(destination,"official_runtime.cjs"))), sources},null,2));
