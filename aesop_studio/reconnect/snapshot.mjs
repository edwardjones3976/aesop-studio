export function recover(sample, previous) {
  const {seed,seat,latest,view} = sample;
  const wire = JSON.stringify({seed,seat,rev:latest,view});
  return {state:JSON.parse(wire), wire};
}
