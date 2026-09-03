"""SQL completion schema provider backed by canonical metastore assets."""

from app.services.metastore.ducklake_manager import MetastoreManager


class CompletionSchemaProvider:
    """Build canonical table records for the browser-side SQL completion index."""

    def __init__(self, metastore: MetastoreManager) -> None:
        self._metastore = metastore

    def build(self) -> dict[str, list[dict]]:
        """Return tables once, retaining their source path and column order."""
        if not self._metastore.is_initialized:
            return {"tables": []}

        assets: list[dict] = []
        try:
            catalogs = self._metastore.list_catalogs()
        except Exception:
            return {"tables": []}

        for catalog in catalogs:
            try:
                schemas = self._metastore.list_schemas(catalog)
            except Exception:
                continue

            for schema_name in schemas:
                try:
                    tables = self._metastore.list_tables_in_schema_with_types(catalog, schema_name)
                except Exception:
                    continue

                for table_info in tables:
                    table_name = table_info["name"]
                    columns = self._metastore.list_columns(catalog, schema_name, table_name)
                    assets.append(
                        {
                            "catalog": catalog,
                            "schema": schema_name,
                            "name": table_name,
                            "qualified_name": f"{catalog}.{schema_name}.{table_name}",
                            "asset_type": table_info.get("table_type", "BASE TABLE"),
                            "columns": [
                                {
                                    **column,
                                    "data_type": column.get("type", ""),
                                    "ordinal": ordinal,
                                }
                                for ordinal, column in enumerate(columns, start=1)
                            ],
                        }
                    )

        return {"tables": assets}
