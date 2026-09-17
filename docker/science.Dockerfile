FROM python:3.12-slim@sha256:78387bc3881b8273120a12ebe6c1ab22b018ccc2c9adf565ae1ac9b536e184ea

LABEL org.opencontainers.image.title="Personal Research Agent scientific Python sandbox"
LABEL org.opencontainers.image.description="Pinned scientific Python stack for approved, model-drafted analysis scripts. Network, mounts and resources are controlled per invocation."

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    MPLBACKEND=Agg \
    MPLCONFIGDIR=/tmp/matplotlib \
    OPENBLAS_NUM_THREADS=2 \
    OMP_NUM_THREADS=2

# Dependencies are installed only at image build time; the analysis run has no network.
RUN pip install --no-cache-dir \
      numpy==2.1.3 \
      pandas==2.2.3 \
      scipy==1.14.1 \
      statsmodels==0.14.4 \
      scikit-learn==1.5.2 \
      matplotlib==3.9.2 \
      openpyxl==3.1.5 \
    && python -c "import numpy, pandas, scipy, statsmodels, sklearn, matplotlib, openpyxl; print('scientific stack ready')"

RUN useradd --create-home --uid 10001 analyst
USER analyst
WORKDIR /work
CMD ["python", "--version"]
