# syntax=docker/dockerfile:1
ARG PYTHON_VERSION=3.12
FROM python:${PYTHON_VERSION}-slim-trixie AS base
FROM base AS build
WORKDIR /src
COPY pyproject.toml .
RUN python -m venv /venv \
    && python -c "import tomllib; p = tomllib.load(open('pyproject.toml', 'rb')); \
print(*p['build-system']['requires'], *p['project']['dependencies'], *p['project']['optional-dependencies']['dev'], sep='\\n')" > /requirements.txt \
    && /venv/bin/pip install --no-cache-dir -r /requirements.txt
COPY README.md LICENSE ./
COPY docs docs
COPY deity_informant_68000 deity_informant_68000
COPY tests tests
RUN /venv/bin/python -m build --no-isolation --outdir /dist \
    && /venv/bin/pip install --no-deps --force-reinstall /dist/*.whl

# SingleStepTests' vectors, by commit.
FROM scratch AS vectors
ADD https://github.com/SingleStepTests/m68000.git#64b253116a3de04aaac4346c43680960dc9b67e5 /

FROM base AS test
ENV PATH="/venv/bin:${PATH}" OMP_NUM_THREADS=2 MKL_NUM_THREADS=2 OPENBLAS_NUM_THREADS=2
COPY --from=build /venv /venv
COPY --from=build /dist /dist
WORKDIR /src
COPY pyproject.toml .
COPY deity_informant_68000 deity_informant_68000
COPY tests tests
WORKDIR /checks
COPY --from=vectors /v1 .vectors
COPY pyproject.toml .
COPY tests tests
CMD ["pytest", "tests/", "-n", "auto", "--dist=worksteal", "--cov=deity_informant_68000", "--cov-fail-under=86"]
