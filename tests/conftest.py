import os

import pytest
from pyspark.sql import SparkSession

os.environ.setdefault("SPARK_LOCAL_HOSTNAME", "localhost")
# Os testes não baixam nem carregam o modelo ONNX de verdade: o lifespan da API dispararia a
# carga numa thread e o processo abortaria no fim (onnxruntime ainda rodando ao encerrar).
os.environ.setdefault("ORCAMENTO_PRECARREGAR_EMBEDDER", "0")


@pytest.fixture(scope="session")
def spark():
    sessao = (
        SparkSession.builder.master("local[1]")
        .appName("testes-despesas")
        .config("spark.sql.shuffle.partitions", "1")
        .config("spark.ui.enabled", "false")
        .getOrCreate()
    )
    yield sessao
    sessao.stop()
