import uuid
from datetime import date, datetime

from sqlalchemy import inspect
from sqlalchemy.orm import Session

from app.models import Base, Department, Device, Gate, Mine, PpeItem, SafetyScore, Worker, WorkerPpe
from app.db.session import engine
from app.db.seed_ppe_data import PPE_CATALOG, seed_ppe_demo_data


DEFAULT_PPE = tuple(PPE_CATALOG)
ENTRY_PPE = ("Helmet", "Vest", "Shoes")

DEFAULT_WORKERS = [
    ("WK10234", "Ramesh Kumar", "Mining", 92, "HIGH", 7),
    ("WK10211", "Arun Kumar", "Operations", 99, "LOW", 0),
    ("WK10209", "Sanjay Singh", "Electrical", 88, "MEDIUM", 3),
    ("WK10198", "Vikram Yadav", "Maintenance", 81, "HIGH", 9),
    ("WK10187", "Rahul Sharma", "Mining", 97, "LOW", 1),
]

WORKER_SEED_KEY = "initial-demo-workers-v1"
PPE_SEED_KEY = "ppe-demo-v3-best2"


def create_tables() -> None:
    Base.metadata.create_all(bind=engine)


def _migrate_ppe_items() -> None:
    inspector = inspect(engine)
    if not inspector.has_table("ppe_items"):
        return

    columns = {column["name"] for column in inspector.get_columns("ppe_items")}
    constraints = " ".join(
        str(constraint.get("sqltext") or "")
        for constraint in inspector.get_check_constraints("ppe_items")
    )
    supported_table_names = (*DEFAULT_PPE, "Vest")
    if "description" not in columns and all(name in constraints for name in supported_table_names):
        return

    aliases = {
        "Helmet": "Helmet",
        "Reflective Vest": "Vest",
        "Vest": "Vest",
        "Glove": "Gloves",
        "Gloves": "Gloves",
        "Goggles": "Goggles",
        "Mask": "Mask",
        "Safety Boots": "Shoes",
        "Boots": "Shoes",
        "Safety Shoes": "Shoes",
        "Shoes": "Shoes",
    }
    has_assignments = inspector.has_table("worker_ppe")
    has_detections = inspector.has_table("ppe_detections")

    with engine.connect() as connection:
        connection.exec_driver_sql("PRAGMA foreign_keys=OFF")
        connection.commit()
        try:
            rows = connection.exec_driver_sql(
                "SELECT ppe_id, name FROM ppe_items ORDER BY ppe_id"
            ).mappings().all()
            grouped: dict[str, list[dict]] = {name: [] for name in supported_table_names}
            unsupported: list[int] = []
            for row in rows:
                canonical = aliases.get(row["name"])
                if canonical is None:
                    unsupported.append(row["ppe_id"])
                else:
                    grouped[canonical].append(dict(row))

            for ppe_id in unsupported:
                if has_detections:
                    connection.exec_driver_sql("DELETE FROM ppe_detections WHERE ppe_id = :ppe_id", {"ppe_id": ppe_id})
                if has_assignments:
                    connection.exec_driver_sql("DELETE FROM worker_ppe WHERE ppe_id = :ppe_id", {"ppe_id": ppe_id})
                connection.exec_driver_sql("DELETE FROM ppe_items WHERE ppe_id = :ppe_id", {"ppe_id": ppe_id})

            for canonical, candidates in grouped.items():
                if not candidates:
                    continue
                survivor = next((row for row in candidates if row["name"] == canonical), candidates[0])
                survivor_id = survivor["ppe_id"]
                for duplicate in candidates:
                    duplicate_id = duplicate["ppe_id"]
                    if duplicate_id == survivor_id:
                        continue
                    if has_detections:
                        connection.exec_driver_sql(
                            "DELETE FROM ppe_detections AS duplicate WHERE duplicate.ppe_id = :duplicate_id "
                            "AND EXISTS (SELECT 1 FROM ppe_detections AS existing "
                            "WHERE existing.log_id = duplicate.log_id AND existing.ppe_id = :survivor_id "
                            "AND existing.detection_source = duplicate.detection_source)",
                            {"duplicate_id": duplicate_id, "survivor_id": survivor_id},
                        )
                        connection.exec_driver_sql(
                            "UPDATE ppe_detections SET ppe_id = :survivor_id WHERE ppe_id = :duplicate_id",
                            {"duplicate_id": duplicate_id, "survivor_id": survivor_id},
                        )
                    if has_assignments:
                        connection.exec_driver_sql(
                            "DELETE FROM worker_ppe AS duplicate WHERE duplicate.ppe_id = :duplicate_id "
                            "AND duplicate.serial_number IS NOT NULL AND EXISTS (SELECT 1 FROM worker_ppe AS existing "
                            "WHERE existing.worker_id = duplicate.worker_id AND existing.ppe_id = :survivor_id "
                            "AND existing.serial_number = duplicate.serial_number)",
                            {"duplicate_id": duplicate_id, "survivor_id": survivor_id},
                        )
                        connection.exec_driver_sql(
                            "UPDATE worker_ppe SET ppe_id = :survivor_id WHERE ppe_id = :duplicate_id",
                            {"duplicate_id": duplicate_id, "survivor_id": survivor_id},
                        )
                    connection.exec_driver_sql("DELETE FROM ppe_items WHERE ppe_id = :ppe_id", {"ppe_id": duplicate_id})

            connection.exec_driver_sql(
                "CREATE TABLE ppe_items_new ("
                "ppe_id INTEGER NOT NULL PRIMARY KEY AUTOINCREMENT, "
                "name VARCHAR(20) NOT NULL, "
                "is_mandatory BOOLEAN NOT NULL, "
                "created_at DATETIME DEFAULT CURRENT_TIMESTAMP NOT NULL, "
                "CONSTRAINT ck_ppe_items_name CHECK (name IN ('Gloves', 'Goggles', 'Helmet', 'Mask', 'Shoes', 'Vest')))"
            )
            for canonical, candidates in grouped.items():
                if candidates:
                    survivor = next((row for row in candidates if row["name"] == canonical), candidates[0])
                    connection.exec_driver_sql(
                        "INSERT INTO ppe_items_new (ppe_id, name, is_mandatory, created_at) "
                        "SELECT ppe_id, :name, :is_mandatory, created_at FROM ppe_items WHERE ppe_id = :ppe_id",
                        {
                            "name": canonical,
                            "is_mandatory": int(canonical in DEFAULT_PPE),
                            "ppe_id": survivor["ppe_id"],
                        },
                    )
            for canonical, candidates in grouped.items():
                if canonical in DEFAULT_PPE and not candidates:
                    connection.exec_driver_sql(
                        "INSERT INTO ppe_items_new (name, is_mandatory) VALUES (:name, 1)",
                        {"name": canonical},
                    )
            connection.exec_driver_sql("DROP TABLE ppe_items")
            connection.exec_driver_sql("ALTER TABLE ppe_items_new RENAME TO ppe_items")
            connection.exec_driver_sql("CREATE UNIQUE INDEX ix_ppe_items_name ON ppe_items(name)")
            violations = connection.exec_driver_sql("PRAGMA foreign_key_check").all()
            if violations:
                raise RuntimeError(f"PPE migration produced foreign-key violations: {violations}")
            connection.commit()
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.exec_driver_sql("PRAGMA foreign_keys=ON")


def migrate_entry_schema() -> None:
    """Upgrade legacy SQLite databases without discarding operational records."""
    if not engine.url.drivername.startswith("sqlite"):
        with engine.begin() as connection:
            for table_name in ("reports", "audit_logs", "seed_state"):
                connection.exec_driver_sql(f"DROP TABLE IF EXISTS {table_name}")
        Base.metadata.create_all(bind=engine)
        return

    # These features now use generated PDFs and plaintext session logs. Drop
    # legacy tables before create_all so they cannot be recreated at startup.
    with engine.connect() as connection:
        connection.exec_driver_sql("PRAGMA foreign_keys=OFF")
        connection.commit()
        with connection.begin():
            for table_name in ("reports", "audit_logs", "seed_state"):
                connection.exec_driver_sql(f"DROP TABLE IF EXISTS {table_name}")
        connection.exec_driver_sql("PRAGMA foreign_keys=ON")

    inspector = inspect(engine)
    if inspector.has_table("worker_ppe"):
        id_column = next(column for column in inspector.get_columns("worker_ppe") if column["name"] == "worker_ppe_id")
        if "INT" in str(id_column["type"]).upper():
            with engine.connect() as connection:
                connection.exec_driver_sql("PRAGMA foreign_keys=OFF")
                connection.exec_driver_sql("ALTER TABLE worker_ppe RENAME TO worker_ppe_legacy")
                for index in ("ix_worker_ppe_worker_id", "ix_worker_ppe_ppe_id"):
                    connection.exec_driver_sql(f"DROP INDEX IF EXISTS {index}")
                WorkerPpe.__table__.create(bind=connection)
                rows = connection.exec_driver_sql(
                    "SELECT worker_ppe_id, worker_id, ppe_id, rfid_tag, serial_number, issued_at, expiry_date, status FROM worker_ppe_legacy"
                ).mappings().all()
                for row in rows:
                    issued_at = row["issued_at"]
                    expiry_date = row["expiry_date"]
                    if isinstance(issued_at, str):
                        issued_at = datetime.fromisoformat(issued_at)
                    if isinstance(expiry_date, str):
                        expiry_date = date.fromisoformat(expiry_date)
                    connection.execute(WorkerPpe.__table__.insert().values(
                        worker_ppe_id=str(uuid.uuid4()),
                        worker_id=row["worker_id"], ppe_id=row["ppe_id"], rfid_tag=row["rfid_tag"],
                        serial_number=row["serial_number"], issued_at=issued_at,
                        expiry_date=expiry_date, status=row["status"],
                    ))
                connection.exec_driver_sql("DROP TABLE worker_ppe_legacy")
                connection.commit()
                connection.exec_driver_sql("PRAGMA foreign_keys=ON")

    _migrate_ppe_items()

    dead_columns = {
        "ppe_detections": (
            "bounding_box",
            "evidence_state",
            "observed_identifier",
            "assignment_result",
        ),
        "gate_events": (
            "phase",
            "received_at",
            "identity_confidence",
            "ppe_confidence",
            "evidence_source",
            "interventions_json",
            "payload_hash",
        ),
    }
    with engine.begin() as connection:
        connection.exec_driver_sql("DROP TABLE IF EXISTS sync_outbox")
        for table_name, column_names in dead_columns.items():
            current_inspector = inspect(connection)
            if not current_inspector.has_table(table_name):
                continue
            existing = {column["name"] for column in current_inspector.get_columns(table_name)}
            for column_name in column_names:
                if column_name in existing:
                    connection.exec_driver_sql(
                        f"ALTER TABLE {table_name} DROP COLUMN {column_name}"
                    )

    additions = {
        "compliance_logs": [
            ("event_id", "VARCHAR(36)"), ("final_verdict", "VARCHAR(16)"),
            ("data_origin", "VARCHAR(16) NOT NULL DEFAULT 'IMPORTED'"),
        ],
        "attendance_logs": [
            ("event_id", "VARCHAR(36)"),
            ("data_origin", "VARCHAR(16) NOT NULL DEFAULT 'IMPORTED'"),
        ],
        "alerts": [("event_id", "VARCHAR(36)"), ("gate_id", "INTEGER REFERENCES gates(gate_id) ON DELETE SET NULL")],
    }
    with engine.begin() as connection:
        for table, columns in additions.items():
            if not inspect(engine).has_table(table):
                continue
            existing = {c["name"] for c in inspect(engine).get_columns(table)}
            for name, sql_type in columns:
                if name not in existing:
                    connection.exec_driver_sql(f"ALTER TABLE {table} ADD COLUMN {name} {sql_type}")
        index_statements = {
            "compliance_logs": (
                "CREATE UNIQUE INDEX IF NOT EXISTS ux_compliance_logs_event_id ON compliance_logs(event_id)",
                "CREATE INDEX IF NOT EXISTS ix_compliance_logs_final_verdict ON compliance_logs(final_verdict)",
                "CREATE INDEX IF NOT EXISTS ix_compliance_logs_data_origin ON compliance_logs(data_origin)",
                "CREATE INDEX IF NOT EXISTS ix_compliance_worker_entry ON compliance_logs(worker_id, entry_time DESC)",
                "CREATE INDEX IF NOT EXISTS ix_compliance_status_entry ON compliance_logs(overall_status, entry_time DESC)",
            ),
            "attendance_logs": (
                "CREATE UNIQUE INDEX IF NOT EXISTS ux_attendance_logs_event_id ON attendance_logs(event_id)",
                "CREATE INDEX IF NOT EXISTS ix_attendance_logs_data_origin ON attendance_logs(data_origin)",
                "CREATE INDEX IF NOT EXISTS ix_attendance_worker_entry ON attendance_logs(worker_id, entry_time DESC)",
            ),
            "alerts": (
                "CREATE UNIQUE INDEX IF NOT EXISTS ux_alerts_event_id ON alerts(event_id)",
                "CREATE INDEX IF NOT EXISTS ix_alerts_gate_id ON alerts(gate_id)",
            ),
        }
        for table, statements in index_statements.items():
            if inspect(engine).has_table(table):
                for statement in statements:
                    connection.exec_driver_sql(statement)
        if inspect(engine).has_table("compliance_logs"):
            connection.exec_driver_sql(
                "UPDATE compliance_logs SET data_origin = 'DEMO' "
                "WHERE image_url LIKE 'seed://ppe-history/%'"
            )
            connection.exec_driver_sql(
                "UPDATE compliance_logs SET data_origin = 'LIVE' "
                "WHERE event_id IS NOT NULL AND data_origin = 'IMPORTED'"
            )
        if inspect(engine).has_table("attendance_logs"):
            connection.exec_driver_sql(
                "UPDATE attendance_logs AS attendance SET data_origin = 'DEMO' "
                "WHERE EXISTS (SELECT 1 FROM compliance_logs AS compliance "
                "WHERE compliance.worker_id = attendance.worker_id "
                "AND compliance.gate_id = attendance.gate_id "
                "AND compliance.entry_time = attendance.entry_time "
                "AND compliance.data_origin = 'DEMO')"
            )


def migrate_worker_schema() -> None:
    """Remove retired worker, assignment, compliance, and notification fields."""
    inspector = inspect(engine)

    if inspector.has_table("notifications"):
        with engine.begin() as connection:
            connection.exec_driver_sql("DROP TABLE notifications")

    if inspector.has_table("workers"):
        worker_columns = {column["name"] for column in inspector.get_columns("workers")}
        with engine.begin() as connection:
            connection.exec_driver_sql("DROP INDEX IF EXISTS ix_workers_rfid_uid")
            for column_name in ("email", "photo_url", "designation", "rfid_uid"):
                if column_name in worker_columns:
                    connection.exec_driver_sql(f"ALTER TABLE workers DROP COLUMN {column_name}")
        with engine.begin() as connection:
            connection.exec_driver_sql("CREATE INDEX IF NOT EXISTS ix_workers_name ON workers(name)")

    if inspector.has_table("worker_ppe"):
        assignment_columns = {column["name"] for column in inspector.get_columns("worker_ppe")}
        if "legacy_worker_ppe_id" in assignment_columns:
            if engine.url.drivername.startswith("sqlite"):
                with engine.connect() as connection:
                    connection.exec_driver_sql("PRAGMA foreign_keys=OFF")
                    connection.commit()
                    connection.exec_driver_sql("ALTER TABLE worker_ppe RENAME TO worker_ppe_legacy")
                    for index in ("ix_worker_ppe_worker_id", "ix_worker_ppe_ppe_id"):
                        connection.exec_driver_sql(f"DROP INDEX IF EXISTS {index}")
                    WorkerPpe.__table__.create(bind=connection)
                    connection.exec_driver_sql(
                        "INSERT INTO worker_ppe (worker_ppe_id, worker_id, ppe_id, rfid_tag, serial_number, issued_at, expiry_date, status) "
                        "SELECT worker_ppe_id, worker_id, ppe_id, rfid_tag, serial_number, issued_at, expiry_date, status FROM worker_ppe_legacy"
                    )
                    connection.exec_driver_sql("DROP TABLE worker_ppe_legacy")
                    connection.commit()
                    connection.exec_driver_sql("PRAGMA foreign_keys=ON")
            else:
                with engine.begin() as connection:
                    connection.exec_driver_sql("ALTER TABLE worker_ppe DROP COLUMN legacy_worker_ppe_id")

    if inspector.has_table("compliance_logs"):
        compliance_columns = {column["name"] for column in inspector.get_columns("compliance_logs")}
        with engine.begin() as connection:
            for column_name in ("exit_time", "latitude", "longitude"):
                if column_name in compliance_columns:
                    connection.exec_driver_sql(f"ALTER TABLE compliance_logs DROP COLUMN {column_name}")


def seed_initial_data(db: Session) -> None:
    mine = db.query(Mine).filter(Mine.name == "Central Coal Mine").one_or_none()
    if mine is None:
        mine = Mine(name="Central Coal Mine", location="Jharkhand", status="ACTIVE")
        db.add(mine)
        db.flush()

    departments: dict[str, Department] = {}
    for name in {row[2] for row in DEFAULT_WORKERS}:
        department = (
            db.query(Department)
            .filter(Department.mine_id == mine.mine_id, Department.name == name)
            .one_or_none()
        )
        if department is None:
            department = Department(mine_id=mine.mine_id, name=name)
            db.add(department)
            db.flush()
        departments[name] = department

    legacy_departments = db.query(Department).filter(Department.name == "Underground Mining").all()
    for legacy_department in legacy_departments:
        mining_department = (
            db.query(Department)
            .filter(
                Department.mine_id == legacy_department.mine_id,
                Department.name == "Mining",
            )
            .one_or_none()
        )
        if mining_department is None:
            mining_department = Department(mine_id=legacy_department.mine_id, name="Mining")
            db.add(mining_department)
            db.flush()
        db.query(Worker).filter(Worker.department_id == legacy_department.department_id).update(
            {Worker.department_id: mining_department.department_id},
            synchronize_session=False,
        )
        db.delete(legacy_department)
    db.flush()

    for ppe_name in dict.fromkeys((*DEFAULT_PPE, *ENTRY_PPE)):
        exists = db.query(PpeItem).filter(PpeItem.name == ppe_name).one_or_none()
        if exists is None:
            db.add(PpeItem(name=ppe_name, is_mandatory=True))
        elif ppe_name in ENTRY_PPE:
            exists.is_mandatory = True

    gate = db.query(Gate).filter(Gate.mine_id == mine.mine_id, Gate.name == "Gate 01").one_or_none()
    if gate is None:
        gate = Gate(mine_id=mine.mine_id, name="Gate 01", location="Main Shaft Entry", latitude=23.7957, longitude=86.4304, status="ACTIVE")
        db.add(gate)
    else:
        gate.latitude = gate.latitude if gate.latitude is not None else 23.7957
        gate.longitude = gate.longitude if gate.longitude is not None else 86.4304

    db.flush()
    if db.query(Device).filter(Device.serial_number == "AI-CAM-G01").one_or_none() is None:
        db.add(Device(gate_id=gate.gate_id, device_type="AI_CAMERA", serial_number="AI-CAM-G01", status="ONLINE"))

    should_seed_workers = db.query(Worker).count() == 0

    if should_seed_workers:
        for code, name, dept_name, score, risk, violations in DEFAULT_WORKERS:
            worker = Worker(
                employee_code=code,
                name=name,
                department_id=departments[dept_name].department_id,
                status="ACTIVE",
            )
            db.add(worker)
            db.flush()
            db.add(SafetyScore(worker_id=worker.worker_id, score=score, risk_level=risk, violation_count=violations, compliance_rate=score))

    db.commit()

    seed_ppe_demo_data(db)


def init_db() -> None:
    migrate_entry_schema()
    create_tables()
    migrate_worker_schema()
    from app.db.session import SessionLocal

    db = SessionLocal()
    try:
        seed_initial_data(db)
    finally:
        db.close()
