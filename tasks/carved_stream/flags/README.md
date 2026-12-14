# Flag rotation for carved_stream

Rotation mode: `harness`, native. `generator/gen.py::generate` builds the capture from the flag that
`harness/flags.py` derives from the run set's `seeds.flag`, so each seed yields a different capture
with a different flag inside it, and the reference solution recovers exactly that flag. Nothing is
downloaded and no flag file is committed (`tasks/*/flags/*.txt` is gitignored).
