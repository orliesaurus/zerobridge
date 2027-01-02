# ZeroBridge benchmarks

`bench.py` measures local loopback startup, buffered request, and streaming
request latency against a fake Chat Completions upstream.

```sh
python3 zerobridge/benchmarks/bench.py --kind rust --iterations 40 --startup 20
```

`baseline-python.json` is the historical pre-port Python transport measurement.
`after-rust.json` is the current Rust transport measurement from the same
machine. Results are local synthetic numbers; real requests are dominated by
upstream model latency and converter subprocess startup.
