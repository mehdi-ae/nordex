"""Charge les CSV de data/ dans BigQuery (dataset raw), en passant par GCS.

Chaîne : data/*.csv  ->  gs://<bucket>/nordex/<date>/  ->  <projet>.<dataset>.<table>

- Toutes les colonnes sont chargées en STRING : le typage se fait en staging (dbt).
- WRITE_TRUNCATE : chaque exécution remplace la table, le script est donc rejouable
  sans créer de doublons.
- Le script s'arrête à la première erreur.

Usage, depuis la racine du repo :
    python ingestion/load_raw.py
"""

import csv
import os
import re
import sys
import time
from datetime import date
from pathlib import Path

from dotenv import load_dotenv
from google.api_core.exceptions import NotFound
from google.cloud import bigquery, storage

REPO_ROOT = Path(__file__).resolve().parents[1]
DATA_DIR = REPO_ROOT / "data"
GCS_PREFIX = "nordex"
REQUIRED_VARS = ["GCP_PROJECT", "GCS_BUCKET", "BQ_DATASET", "BQ_LOCATION"]

# Règle BigQuery : lettres, chiffres, underscores, et pas de chiffre en premier.
VALID_COLUMN = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def load_config() -> dict:
    """Charge .env et retourne la configuration. S'arrête si une variable manque."""
    load_dotenv(REPO_ROOT / ".env")
    missing = [name for name in REQUIRED_VARS if not os.environ.get(name)]
    if missing:
        sys.exit(f"Variables manquantes dans .env : {', '.join(missing)}")
    return {
        "project": os.environ["GCP_PROJECT"],
        "bucket": os.environ["GCS_BUCKET"],
        "dataset": os.environ["BQ_DATASET"],
        "location": os.environ["BQ_LOCATION"],
    }


def read_header(csv_path: Path) -> list[str]:
    """Lit uniquement la première ligne du CSV et retourne les noms de colonnes."""
    with open(csv_path, newline="", encoding="utf-8") as f:
        header = next(csv.reader(f), None)
    if not header:
        raise ValueError(f"{csv_path.name} est vide ou n'a pas d'en-tête")
    return header


def validate_columns(columns: list[str], file_name: str) -> None:
    """Vérifie que les noms de colonnes sont acceptés par BigQuery et uniques."""
    invalid = [c for c in columns if not VALID_COLUMN.match(c)]
    if invalid:
        raise ValueError(f"{file_name} : noms de colonnes invalides pour BigQuery : {invalid}")
    duplicates = {c for c in columns if columns.count(c) > 1}
    if duplicates:
        raise ValueError(f"{file_name} : colonnes en double : {sorted(duplicates)}")


def count_data_rows(csv_path: Path) -> int:
    """Compte les enregistrements du CSV, en-tête exclu.

    On passe par csv.reader plutôt que de compter les lignes du fichier :
    une valeur entre guillemets peut contenir un retour à la ligne.
    """
    with open(csv_path, newline="", encoding="utf-8") as f:
        return sum(1 for _ in csv.reader(f)) - 1


def upload_to_gcs(storage_client: storage.Client, bucket_name: str, csv_path: Path, run_date: str) -> str:
    """Envoie le fichier vers nordex/<run_date>/<nom>.csv et retourne son URI gs://."""
    blob_name = f"{GCS_PREFIX}/{run_date}/{csv_path.name}"
    storage_client.bucket(bucket_name).blob(blob_name).upload_from_filename(str(csv_path))
    return f"gs://{bucket_name}/{blob_name}"


def load_to_bigquery(bq_client: bigquery.Client, uri: str, table_id: str, columns: list[str], location: str) -> None:
    """Charge l'URI dans table_id (schéma 100 % STRING, remplace la table) et attend la fin du job."""
    job_config = bigquery.LoadJobConfig(
        schema=[bigquery.SchemaField(name, "STRING") for name in columns],
        source_format=bigquery.SourceFormat.CSV,
        skip_leading_rows=1,
        allow_quoted_newlines=True,
        write_disposition=bigquery.WriteDisposition.WRITE_TRUNCATE,
    )
    job = bq_client.load_table_from_uri(uri, table_id, job_config=job_config, location=location)
    job.result()  # bloque jusqu'à la fin du job, lève une exception en cas d'échec


def check_row_count(bq_client: bigquery.Client, table_id: str, expected: int) -> int:
    """Compare le nombre de lignes de la table au fichier. Lève une erreur si différent."""
    actual = bq_client.get_table(table_id).num_rows
    if actual != expected:
        raise RuntimeError(f"{table_id} : {actual} lignes chargées, {expected} attendues")
    return actual


def main() -> None:
    config = load_config()
    run_date = date.today().isoformat()

    csv_files = sorted(DATA_DIR.glob("*.csv"))
    if not csv_files:
        sys.exit(f"Aucun CSV dans {DATA_DIR}. Lance d'abord : python generators/run_all.py")

    bq_client = bigquery.Client(project=config["project"], location=config["location"])
    storage_client = storage.Client(project=config["project"])

    dataset_id = f"{config['project']}.{config['dataset']}"
    try:
        bq_client.get_dataset(dataset_id)
    except NotFound:
        sys.exit(f"Le dataset {dataset_id} n'existe pas. Crée-le avant de lancer le chargement.")

    print(f"Chargement de {len(csv_files)} fichiers vers {dataset_id} (run {run_date})\n")
    start = time.time()
    total_rows = 0

    for csv_path in csv_files:
        table_id = f"{dataset_id}.{csv_path.stem}"
        columns = read_header(csv_path)
        validate_columns(columns, csv_path.name)
        expected = count_data_rows(csv_path)

        uri = upload_to_gcs(storage_client, config["bucket"], csv_path, run_date)
        load_to_bigquery(bq_client, uri, table_id, columns, config["location"])
        rows = check_row_count(bq_client, table_id, expected)

        total_rows += rows
        print(f"  ✔ {csv_path.stem:<22} {rows:>9,} lignes  {len(columns):>3} colonnes")

    print(f"\n{len(csv_files)} tables, {total_rows:,} lignes chargées en {time.time() - start:.1f}s")


if __name__ == "__main__":
    main()