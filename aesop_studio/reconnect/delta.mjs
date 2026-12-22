export function recover(sample, previous) {
  const {seed,seat,latest,view,base,rev} = sample;
  if (!previous || previous.seed!==seed || previous.seat!==seat ||
      previous.rev!==rev || JSON.stringify(previous.view)!==JSON.stringify(base)) {
    const wire = JSON.stringify({seed,seat,rev:latest,view});
    return {state:JSON.parse(wire), wire};
  }
  const changes = {};
  for (const key of Object.keys(view)) {
    if (JSON.stringify(base[key])!==JSON.stringify(view[key])) changes[key]=view[key];
  }
  const wire=JSON.stringify({seed,seat,rev:latest,changes});
  const data=JSON.parse(wire);
  return {state:{seed,seat,rev:data.rev,view:{...previous.view,...data.changes}},
          wire};
}
