export function benchmark(cases, recover) {
  function canonical(value) {
    return JSON.stringify(value, (_, v) => v && typeof v === "object" && !Array.isArray(v)
      ? Object.fromEntries(Object.keys(v).sort().map(k => [k, v[k]])) : v);
  }
  function decode(wire, previous) {
    const payload=JSON.parse(wire);
    if (payload.k === 0) return {seed:payload.s,seat:payload.e,rev:payload.r,view:payload.v};
    if (payload.k === 1) {
      if (payload.s !== previous.seed || payload.e !== previous.seat ||
          payload.f !== previous.rev) throw Error("wrong base");
      const view=JSON.parse(JSON.stringify(previous.view));
      for (const [op, path, value] of payload.p) {
        let target=view;
        if (!path.length) throw Error("empty path");
        for (const key of path.slice(0,-1)) {
          if (!Object.hasOwn(target,key)) throw Error("unknown field");
          target=target[key];
        }
        const key=path.at(-1);
        if (op==="d") delete target[key];
        else if (op==="s") Object.defineProperty(target,key,{value,writable:true,enumerable:true,configurable:true});
        else throw Error("unknown operation");
      }
      return {seed:payload.s,seat:payload.e,rev:payload.r,view};
    }
    if (payload.changes) {
      const {changes,...identity}=payload;
      return {...identity, view:{...previous.view,...changes}};
    }
    return payload;
  }
  let warmBytes=0, coldBytes=0;
  const times=[];
  const start=process.memoryUsage().heapUsed;
  let high=start;
  for (const sample of cases) {
    const {seed,seat,latest,view,base,rev}=sample;
    const expected=canonical({seed,seat,rev:latest,view});
    const prior={seed,seat,rev,view:base};
    const states=[prior,null,{...prior,rev:rev-1},{...prior,seat:seat^1},
      {...prior,view:{}},{seed,seat,rev:latest,view},{...prior,seed:seed+1},{...prior,rev:latest+1}];
    for (const cached of states) {
      const before=JSON.stringify([sample,cached]);
      const t=performance.now();
      const result=recover(sample,cached);
      times.push(performance.now()-t);
      if (JSON.stringify([sample,cached])!==before) throw Error("input mutated");
      if (canonical(result.state)!==expected) throw Error("private view mismatch");
      if (typeof result.wire!=="string" || !result.wire.length) throw Error("missing payload");
      if (canonical(decode(result.wire,cached))!==expected) throw Error("wire reconstruction failed");
      const bytes=Buffer.byteLength(result.wire,"utf8");
      if (cached===prior) warmBytes+=bytes;
      if (cached===null) coldBytes+=bytes;
    }
    high=Math.max(high,process.memoryUsage().heapUsed);
  }
  times.sort((a,b)=>a-b);
  return {hands:cases.length,samples:times.length,warmBytes,coldBytes,
          p95us:Math.round(1000*times[Math.ceil(times.length*.95)-1]),heapGrowth:high-start};
}
