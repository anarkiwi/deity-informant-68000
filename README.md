# Deity Informant 68000

A Python 3.12+ instruction provider for the [Motorola 68000](docs/provider.md).
It emits instructions and ordered access sites in
[Deity Informant IR](https://github.com/anarkiwi/deity-informant-ir).

```sh
pip install -e '.[dev]'
git clone https://github.com/SingleStepTests/m68000 .agent-tmp/m68000
ln -s .agent-tmp/m68000/v1 .vectors
pytest -n auto --dist=worksteal --cov=deity_informant_68000 --cov-fail-under=86
```

```python
from deity_informant_ir import Address, Site
from deity_informant_68000 import M68000

site = Site(Address("m", 0x1000), "flat", 0)
instruction = M68000.effects(site, bytes.fromhex("60 fe"))
assert instruction.operations[-1].aux == 0x1000
```

The [provider guide](docs/provider.md) covers the register file, unsupported
instructions and verification.
