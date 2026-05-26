FROM apache/superset:4.1.1

USER root
RUN pip install --no-cache-dir \
    'numpy==1.23.5' \
    'sqlalchemy-bigquery>=1.11.0' \
    'google-cloud-bigquery>=3.20.0'
USER superset
