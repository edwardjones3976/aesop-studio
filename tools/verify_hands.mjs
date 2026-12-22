// Node 26. Run outside the game tree. Resolve the game's bundler-style imports in memory.
import {registerHooks} from 'node:module';
import {readFileSync} from 'node:fs';
import {createHash} from 'node:crypto';
import assert from 'node:assert/strict';
import {pathToFileURL} from 'node:url';
import {resolve} from 'node:path';

const ts=(await import(pathToFileURL(resolve(process.argv[3])))).default;
registerHooks({
  resolve(name, context, next) {
    if (name.startsWith('.') && context.parentURL?.endsWith('.ts') && !name.endsWith('.ts'))
      name += '.ts';
    return next(name, context);
  },
  load(url, context, next) {
    if (!url.endsWith('.ts')) return next(url, context);
    const source = ts.transpileModule(readFileSync(new URL(url),'utf8'), {compilerOptions:{module:ts.ModuleKind.ESNext,target:ts.ScriptTarget.ES2022}}).outputText;
    return {format:'module', shortCircuit:true, source};
  }
});
const game = path => import(pathToFileURL(resolve(process.argv[2], 'server', path)));
const {Match} = await game('match.ts');
const {bidWhist} = await game('games/index.ts');
const {Rooms} = await game('rooms.ts');
const rooms = new Rooms(()=>{}, {walkers:0});
try {
  const me = rooms.create('North');
  rooms.connected(me.memberId);
  rooms.disconnected(me.memberId);
  assert.throws(()=>rooms.resume('invalid'), e=>e.code === 'bad-token');
  assert.deepEqual(rooms.resume(me.token), me);
  rooms.connected(me.memberId);
} finally { rooms.close(); }

function deal(seed) {
  return cards => {
    const deck = cards.slice();
    for (let i=deck.length-1;i>0;i--) {
      seed = (Math.imul(1664525,seed) + 1013904223) >>> 0;
      const j = Math.floor((i+1)*seed/4294967296);
      [deck[i],deck[j]] = [deck[j],deck[i]];
    }
    return deck;
  };
}
const cases = [];
let moves=0, privateViews=0;
for(let i=0;i<128;i++) {
  const seed=i<120?31001+i:41001+i-120;
  const disconnect=1+((i*13) % 45);
  const reconnect=disconnect+1+(i % 7);
  const match = new Match(bidWhist,undefined,deal(seed),()=>{});
  match.humans.fill(true);
  match.start();
  let sample, count=0;
  while (!['hand-over','game-over'].includes(match.state.phase)) {
    assert(++count<=80);
    const seat=match.state.turn;
    for (let s=0;s<4;s++) {
      const view=match.view(s);
      assert.deepEqual(view.hand,match.state.hands[s]);
      assert(!('hands' in view || 'kitty' in view));
      for(const other of match.state.hands.filter((_,i)=>i!==s))
        for(const card of other) assert(!JSON.stringify(view).includes(JSON.stringify(card)));
      privateViews++;
    }
    assert.equal(match.view(null).hand,null);
    const action=bidWhist.chooseAction(match.view(seat));
    const req={actionId:'a'+count,expectedRevision:match.revision,action};
    if(count===disconnect) sample={seed,seat,rev:match.revision,base:match.view(seat)};
    assert.equal(match.act(seat,req).ok,true);
    const state=JSON.stringify(match.state);
    assert.equal(match.act(seat,req).duplicate,true);
    assert.equal(match.act(seat,{...req,actionId:'stale'}).error,'stale-revision');
    assert.equal(match.act(seat,{...req,action:{}}).error,'action-id-reused');
    assert.equal(match.revision,req.expectedRevision+1);
    assert.equal(JSON.stringify(match.state),state);
    moves++;
    if(count===reconnect) cases.push({...sample,latest:match.revision,view:match.view(sample.seat)});
  }
  assert(['hand-over','game-over'].includes(match.state.phase));
  match.stop();
}
assert.equal(cases.length,128);
console.log(JSON.stringify({hands:cases.length,moves,privateViews,roomResume:true}));
import {writeFileSync} from 'node:fs';
if (process.argv[4]) writeFileSync(process.argv[4], JSON.stringify(cases.slice(120))+'\n',{flag:'wx'});
const manifest = {
  "snapshot": "ab73d7e348c561e32e2a41bbb5aaa597de81920a826d70e28573fceaa493865a",
  "delta": "4dfe9e4850e90d1db4918a021ef8a92a42f8a014c7781e6f5c732cceae1ad710",
  "structural": "1d162b5c05ca2f6c29297fd7d6d5ad2755c167049adb38b5c2a548b01526aa87"
};
for (const name of Object.keys(manifest)) {
  const bytes=readFileSync(new URL('../aesop_studio/reconnect/'+name+'.mjs',import.meta.url),'utf8').replaceAll('\r\n','\n');
  assert.equal(createHash("sha256").update(bytes).digest("hex"),manifest[name]);
  const {recover}=await import('../aesop_studio/reconnect/'+name+'.mjs');
  const {benchmark}=await import('../aesop_studio/reconnect/bench.mjs');
  console.log(JSON.stringify({name,...benchmark(cases.slice(0,120),recover)}));
}
