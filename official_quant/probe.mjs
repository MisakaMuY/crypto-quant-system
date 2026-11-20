// Executed INSIDE the official source tree. No old app, broker, bridge or ledger.
import fs from "node:fs";
import {spawnSync} from "node:child_process";
import {fileURLToPath} from "node:url";
import {OkxRestClient} from "../../packages/core/dist/index.js";
const option = name => {const i=process.argv.indexOf(name);return i<0?undefined:process.argv[i+1];};
const python=option("--python");
if (!python) throw Error("Specify Python executable with --python");
const config={baseUrl:"https://www.okx.com",timeoutMs:15000,modules:[],demo:true,
  readOnly:true,hasAuth:false,profile:"misaka-quant-public",site:"global",sourceTag:"",
  proxyUrl:option("--proxy"),verbose:false};
try {
 const client=new OkxRestClient(config);
 const stamp=await client.publicGet("/api/v5/public/time",{},undefined,true);
 const candles=await client.publicGet("/api/v5/market/candles",{instId:"BTC-USDT-SWAP",bar:"5m",limit:"80"},undefined,true);
 const cutoff=Number(stamp.data[0].ts);
 const rows=candles.data.filter(r=>r[8]==="1" && Number(r[0])+300000<=cutoff);
 const childEnv={...process.env};delete childEnv.PYTHONPATH;
 const adapter=spawnSync(python,[fileURLToPath(new URL("strategy_adapter.py",import.meta.url))],
  {encoding:"utf8",timeout:15000,windowsHide:true,env:childEnv});
 if (adapter.status!==0) throw Error("INDEPENDENT_STRATEGY_LOAD_FAILED");
 const catalog=JSON.parse(adapter.stdout);
 const report={official_sdk:true,legacy_runtime_loaded:false,private_calls:0,orders_submitted:0,
  confirmed_5m_bars:rows.length,strategy_count:catalog.strategies.length,
  strategies:catalog.strategies.map(x=>({id:x.spec.strategy_id,version:x.spec.strategy_version,scope:x.scope})),
  automatic_execution_implemented:false};
 const output=option("--output");if(output)fs.writeFileSync(output,JSON.stringify(report,null,2));
 console.log(JSON.stringify(report));
} catch { console.error("Official read-only probe failed; no orders submitted.");process.exitCode=1; }
