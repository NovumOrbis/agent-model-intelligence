from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from src.contract_validation import LocalSchemaValidator, SchemaError


class SchemaResourceTests(unittest.TestCase):
    def test_packaged_schema_resources_and_refs_are_available(self) -> None:
        validator = LocalSchemaValidator()
        validator.assert_local_references()
        self.assertIn("1.2.0", validator.load_schema("common.schema.json")[1]["$defs"]["schemaVersion"]["enum"])

    def test_missing_schema_resource_fails_closed(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            validator = LocalSchemaValidator(Path(temporary))
            with self.assertRaisesRegex(SchemaError, "schema not found: channel_pointer.schema.json"):
                validator.load_schema("channel_pointer.schema.json")


if __name__ == "__main__":
    unittest.main()
