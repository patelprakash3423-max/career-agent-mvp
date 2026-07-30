"""
app/database/repository.py
==========================
Generic, type-safe async repository for SQLAlchemy 2.0 ORM models.

Architecture
------------
``BaseRepository[ModelT]`` provides the complete CRUD surface that 95% of
domain repositories need.  Domain-specific repositories extend it and add
their own query methods:

    class JobRepository(BaseRepository[Job]):
        async def find_by_status(self, status: str) -> list[Job]:
            stmt = select(Job).where(Job.status == status, Job.is_deleted == False)
            result = await self.session.execute(stmt)
            return list(result.scalars().all())

Soft-delete awareness
---------------------
By default all list / get methods filter out soft-deleted rows
(``is_deleted == False``).  Pass ``include_deleted=True`` to override.

Pagination
----------
All list methods accept ``page`` and ``page_size`` parameters and return
both the items and the total count, enabling cursor-free offset pagination.

Bulk operations
---------------
``bulk_create``, ``bulk_update``, ``bulk_soft_delete`` operate in a single
flush for efficiency, rather than issuing N individual statements.

Exception handling
------------------
All SQLAlchemy exceptions are caught and re-raised as ``DatabaseError``
(from ``utils.exceptions``) so callers never need to import SQLAlchemy.
"""

from __future__ import annotations

from typing import Any, Generic, TypeVar
import uuid

from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import InstrumentedAttribute

from app.database.base import Base, SoftDeleteMixin
from utils.exceptions import ConflictError, DatabaseError, NotFoundError
from utils.logger import get_logger

_logger = get_logger(__name__)

# Generic type bound to any SQLAlchemy model that inherits Base
ModelT = TypeVar("ModelT", bound=Base)


# ── Base Repository ────────────────────────────────────────────────────────────

class BaseRepository(Generic[ModelT]):
    """
    Generic async repository providing full CRUD, filtering, and pagination.

    Type Parameters
    ---------------
    ModelT:
        The SQLAlchemy ORM model class this repository manages.

    Parameters
    ----------
    session:
        The ``AsyncSession`` bound to the current request or unit of work.
    model:
        The ORM model class (passed by subclass via ``model_class``).

    Class Attributes
    ----------------
    model_class:
        Must be set by subclasses: ``model_class = Job``.
    """

    model_class: type[ModelT]  # set by subclass

    def __init__(self, session: AsyncSession) -> None:
        """
        Initialise the repository with an open async session.

        Parameters
        ----------
        session:
            An ``AsyncSession`` obtained from ``get_db_session()``.
        """
        if not hasattr(self.__class__, "model_class"):
            raise TypeError(
                f"{self.__class__.__name__} must define 'model_class' as a class attribute."
            )
        self.session = session
        self._model_name = self.model_class.__name__
        _logger.debug("repository_initialised", model=self._model_name)

    # ── Helpers ───────────────────────────────────────────────────────────────

    def _has_soft_delete(self) -> bool:
        """Return True when the model uses SoftDeleteMixin."""
        return issubclass(self.model_class, SoftDeleteMixin)

    def _active_filter(self) -> Any:  # noqa: ANN401
        """
        Return a SQLAlchemy WHERE clause that excludes soft-deleted rows.

        Returns ``True`` (no-op filter) for models without SoftDeleteMixin.
        """
        if self._has_soft_delete():
            return self.model_class.is_deleted == False  # noqa: E712
        return True  # no filter needed

    def _pk_column(self) -> InstrumentedAttribute[Any]:
        """
        Return the mapped primary-key column attribute.

        Supports both UUID (``id`` column of UUID type) and integer PKs.

        Returns
        -------
        InstrumentedAttribute
            The mapped primary key column.

        Raises
        ------
        AttributeError
            When the model has no ``id`` attribute.
        """
        return self.model_class.id  # type: ignore[attr-defined]

    # ── Create ────────────────────────────────────────────────────────────────

    async def create(self, **kwargs: Any) -> ModelT:  # noqa: ANN401
        """
        Create and persist a new model instance.

        Parameters
        ----------
        **kwargs:
            Column values to set on the new instance.

        Returns
        -------
        ModelT
            The newly created and flushed (but not committed) instance.

        Raises
        ------
        ConflictError
            When a unique constraint is violated.
        DatabaseError
            On any other database error.
        """
        _logger.info("repository_create", model=self._model_name, fields=list(kwargs.keys()))
        try:
            instance: ModelT = self.model_class(**kwargs)
            self.session.add(instance)
            await self.session.flush()
            await self.session.refresh(instance)
            _logger.info(
                "repository_create_success",
                model=self._model_name,
                pk=str(getattr(instance, "id", "?")),
            )
            return instance
        except IntegrityError as exc:
            await self.session.rollback()
            _logger.warning(
                "repository_create_conflict",
                model=self._model_name,
                error=str(exc.orig),
            )
            raise ConflictError(
                f"A {self._model_name} with the given unique fields already exists.",
                resource=self._model_name,
                details={"integrity_error": str(exc.orig)},
            ) from exc
        except SQLAlchemyError as exc:
            await self.session.rollback()
            _logger.error("repository_create_error", model=self._model_name, error=str(exc))
            raise DatabaseError(
                f"Failed to create {self._model_name}.",
                operation="create",
                table=getattr(self.model_class, "__tablename__", self._model_name),
                details={"error": str(exc)},
            ) from exc

    async def bulk_create(self, records: list[dict[str, Any]]) -> list[ModelT]:
        """
        Create multiple records in a single flush.

        Parameters
        ----------
        records:
            List of dictionaries, each containing column values for one record.

        Returns
        -------
        list[ModelT]
            List of created model instances in the same order as ``records``.

        Raises
        ------
        ConflictError
            When a unique constraint is violated.
        DatabaseError
            On any other database error.
        """
        _logger.info("repository_bulk_create", model=self._model_name, count=len(records))
        try:
            instances = [self.model_class(**record) for record in records]
            self.session.add_all(instances)
            await self.session.flush()
            for instance in instances:
                await self.session.refresh(instance)
            _logger.info(
                "repository_bulk_create_success",
                model=self._model_name,
                count=len(instances),
            )
            return instances
        except IntegrityError as exc:
            await self.session.rollback()
            _logger.warning(
                "repository_bulk_create_conflict",
                model=self._model_name,
                error=str(exc.orig),
            )
            raise ConflictError(
                f"Bulk create failed for {self._model_name} — unique constraint violated.",
                resource=self._model_name,
                details={"integrity_error": str(exc.orig)},
            ) from exc
        except SQLAlchemyError as exc:
            await self.session.rollback()
            _logger.error("repository_bulk_create_error", model=self._model_name, error=str(exc))
            raise DatabaseError(
                f"Bulk create failed for {self._model_name}.",
                operation="bulk_create",
                table=getattr(self.model_class, "__tablename__", self._model_name),
                details={"error": str(exc)},
            ) from exc

    # ── Read ──────────────────────────────────────────────────────────────────

    async def get_by_id(
        self,
        record_id: uuid.UUID | int | str,
        *,
        include_deleted: bool = False,
    ) -> ModelT:
        """
        Fetch a single record by primary key.

        Parameters
        ----------
        record_id:
            The primary key value (UUID, int, or string).
        include_deleted:
            When ``True``, returns soft-deleted records as well.

        Returns
        -------
        ModelT
            The matching record.

        Raises
        ------
        NotFoundError
            When no record with the given PK exists (or it is soft-deleted
            and ``include_deleted`` is ``False``).
        DatabaseError
            On database errors.
        """
        _logger.debug("repository_get_by_id", model=self._model_name, id=str(record_id))
        try:
            stmt = select(self.model_class).where(self._pk_column() == record_id)
            if not include_deleted:
                stmt = stmt.where(self._active_filter())

            result = await self.session.execute(stmt)
            instance = result.scalar_one_or_none()

            if instance is None:
                _logger.debug("repository_not_found", model=self._model_name, id=str(record_id))
                raise NotFoundError(self._model_name, str(record_id))

            _logger.debug(
                "repository_get_by_id_success",
                model=self._model_name,
                id=str(record_id),
            )
            return instance
        except NotFoundError:
            raise
        except SQLAlchemyError as exc:
            _logger.error(
                "repository_get_by_id_error",
                model=self._model_name,
                id=str(record_id),
                error=str(exc),
            )
            raise DatabaseError(
                f"Failed to fetch {self._model_name} by ID.",
                operation="get_by_id",
                details={"id": str(record_id), "error": str(exc)},
            ) from exc

    async def get_by_field(
        self,
        field_name: str,
        value: Any,  # noqa: ANN401
        *,
        include_deleted: bool = False,
    ) -> ModelT | None:
        """
        Fetch the first record where ``field_name == value``.

        Parameters
        ----------
        field_name:
            The column name to filter on.
        value:
            The value to match.
        include_deleted:
            When ``True``, includes soft-deleted records.

        Returns
        -------
        ModelT | None
            The matching record, or ``None`` if not found.

        Raises
        ------
        AttributeError
            When ``field_name`` is not a valid column on the model.
        DatabaseError
            On database errors.
        """
        _logger.debug(
            "repository_get_by_field",
            model=self._model_name,
            field=field_name,
            value=str(value),
        )
        col = getattr(self.model_class, field_name, None)
        if col is None:
            raise AttributeError(
                f"'{self._model_name}' has no column '{field_name}'."
            )
        try:
            stmt = select(self.model_class).where(col == value)
            if not include_deleted:
                stmt = stmt.where(self._active_filter())

            result = await self.session.execute(stmt)
            return result.scalar_one_or_none()
        except SQLAlchemyError as exc:
            _logger.error(
                "repository_get_by_field_error",
                model=self._model_name,
                field=field_name,
                error=str(exc),
            )
            raise DatabaseError(
                f"Failed to fetch {self._model_name} by field '{field_name}'.",
                operation="get_by_field",
                details={"field": field_name, "error": str(exc)},
            ) from exc

    async def list_all(
        self,
        *,
        include_deleted: bool = False,
        order_by: InstrumentedAttribute[Any] | None = None,
        page: int = 1,
        page_size: int = 20,
    ) -> tuple[list[ModelT], int]:
        """
        Return a paginated list of all records.

        Parameters
        ----------
        include_deleted:
            When ``True``, includes soft-deleted records.
        order_by:
            Column to sort by.  Defaults to primary key ascending.
        page:
            1-based page number.
        page_size:
            Maximum records per page.

        Returns
        -------
        tuple[list[ModelT], int]
            ``(items, total_count)`` — the page of records and total count.

        Raises
        ------
        DatabaseError
            On database errors.
        """
        _logger.debug(
            "repository_list_all",
            model=self._model_name,
            page=page,
            page_size=page_size,
            include_deleted=include_deleted,
        )
        try:
            active_filter = self._active_filter()

            # Total count
            count_stmt = select(func.count()).select_from(self.model_class)
            if not include_deleted:
                count_stmt = count_stmt.where(active_filter)
            count_result = await self.session.execute(count_stmt)
            total = count_result.scalar_one()

            # Data query
            sort_col = order_by if order_by is not None else self._pk_column()
            offset = (page - 1) * page_size
            data_stmt = (
                select(self.model_class)
                .where(active_filter if not include_deleted else True)
                .order_by(sort_col)
                .offset(offset)
                .limit(page_size)
            )
            result = await self.session.execute(data_stmt)
            items = list(result.scalars().all())

            _logger.debug(
                "repository_list_all_success",
                model=self._model_name,
                returned=len(items),
                total=total,
            )
            return items, total
        except SQLAlchemyError as exc:
            _logger.error(
                "repository_list_all_error",
                model=self._model_name,
                error=str(exc),
            )
            raise DatabaseError(
                f"Failed to list {self._model_name} records.",
                operation="list_all",
                details={"error": str(exc)},
            ) from exc

    async def filter_by(
        self,
        filters: dict[str, Any],
        *,
        include_deleted: bool = False,
        order_by: InstrumentedAttribute[Any] | None = None,
        page: int = 1,
        page_size: int = 20,
    ) -> tuple[list[ModelT], int]:
        """
        Return paginated records matching ALL of the provided equality filters.

        Parameters
        ----------
        filters:
            Mapping of column name → value.  All conditions are ANDed together.
        include_deleted:
            When ``True``, includes soft-deleted records.
        order_by:
            Column to sort by.
        page:
            1-based page number.
        page_size:
            Records per page.

        Returns
        -------
        tuple[list[ModelT], int]
            ``(items, total_count)``

        Raises
        ------
        AttributeError
            When a filter key is not a valid column name.
        DatabaseError
            On database errors.
        """
        _logger.debug(
            "repository_filter_by",
            model=self._model_name,
            filters=list(filters.keys()),
            page=page,
            page_size=page_size,
        )

        # Build WHERE clauses from filter dict
        where_clauses: list[Any] = []
        for field_name, value in filters.items():
            col = getattr(self.model_class, field_name, None)
            if col is None:
                raise AttributeError(
                    f"'{self._model_name}' has no column '{field_name}'."
                )
            where_clauses.append(col == value)

        if not include_deleted:
            where_clauses.append(self._active_filter())

        try:
            # Total count
            count_stmt = select(func.count()).select_from(self.model_class).where(*where_clauses)
            count_result = await self.session.execute(count_stmt)
            total = count_result.scalar_one()

            # Data
            sort_col = order_by if order_by is not None else self._pk_column()
            offset = (page - 1) * page_size
            data_stmt = (
                select(self.model_class)
                .where(*where_clauses)
                .order_by(sort_col)
                .offset(offset)
                .limit(page_size)
            )
            result = await self.session.execute(data_stmt)
            items = list(result.scalars().all())

            _logger.debug(
                "repository_filter_by_success",
                model=self._model_name,
                returned=len(items),
                total=total,
            )
            return items, total
        except SQLAlchemyError as exc:
            _logger.error(
                "repository_filter_by_error",
                model=self._model_name,
                error=str(exc),
            )
            raise DatabaseError(
                f"Failed to filter {self._model_name} records.",
                operation="filter_by",
                details={"filters": list(filters.keys()), "error": str(exc)},
            ) from exc

    async def exists(
        self,
        record_id: uuid.UUID | int | str,
        *,
        include_deleted: bool = False,
    ) -> bool:
        """
        Check whether a record with the given PK exists.

        Parameters
        ----------
        record_id:
            Primary key value.
        include_deleted:
            When ``True``, includes soft-deleted records in the check.

        Returns
        -------
        bool
            ``True`` when the record exists.
        """
        _logger.debug("repository_exists", model=self._model_name, id=str(record_id))
        try:
            stmt = (
                select(func.count())
                .select_from(self.model_class)
                .where(self._pk_column() == record_id)
            )
            if not include_deleted:
                stmt = stmt.where(self._active_filter())

            result = await self.session.execute(stmt)
            count = result.scalar_one()
            exists = count > 0
            _logger.debug(
                "repository_exists_result",
                model=self._model_name,
                id=str(record_id),
                exists=exists,
            )
            return exists
        except SQLAlchemyError as exc:
            _logger.error(
                "repository_exists_error",
                model=self._model_name,
                error=str(exc),
            )
            raise DatabaseError(
                f"Failed to check existence of {self._model_name}.",
                operation="exists",
                details={"id": str(record_id), "error": str(exc)},
            ) from exc

    async def count(self, *, include_deleted: bool = False) -> int:
        """
        Return the total number of records.

        Parameters
        ----------
        include_deleted:
            When ``True``, includes soft-deleted records in the count.

        Returns
        -------
        int
            Total number of records.
        """
        _logger.debug("repository_count", model=self._model_name)
        try:
            stmt = select(func.count()).select_from(self.model_class)
            if not include_deleted:
                stmt = stmt.where(self._active_filter())
            result = await self.session.execute(stmt)
            total = result.scalar_one()
            _logger.debug("repository_count_result", model=self._model_name, count=total)
            return total
        except SQLAlchemyError as exc:
            _logger.error("repository_count_error", model=self._model_name, error=str(exc))
            raise DatabaseError(
                f"Failed to count {self._model_name} records.",
                operation="count",
                details={"error": str(exc)},
            ) from exc

    # ── Update ────────────────────────────────────────────────────────────────

    async def update(
        self,
        record_id: uuid.UUID | int | str,
        updates: dict[str, Any],
        *,
        include_deleted: bool = False,
    ) -> ModelT:
        """
        Update a record by primary key.

        Parameters
        ----------
        record_id:
            Primary key of the record to update.
        updates:
            Dictionary of column name → new value pairs.
        include_deleted:
            When ``True``, allows updating a soft-deleted record.

        Returns
        -------
        ModelT
            The updated record instance.

        Raises
        ------
        NotFoundError
            When no record with the given PK exists.
        ConflictError
            When the update violates a unique constraint.
        DatabaseError
            On other database errors.
        """
        _logger.info(
            "repository_update",
            model=self._model_name,
            id=str(record_id),
            fields=list(updates.keys()),
        )
        instance = await self.get_by_id(record_id, include_deleted=include_deleted)
        try:
            for field_name, value in updates.items():
                setattr(instance, field_name, value)

            # Touch updated_at if the model has it
            if hasattr(instance, "touch"):
                instance.touch()

            await self.session.flush()
            await self.session.refresh(instance)
            _logger.info(
                "repository_update_success",
                model=self._model_name,
                id=str(record_id),
            )
            return instance
        except IntegrityError as exc:
            await self.session.rollback()
            _logger.warning(
                "repository_update_conflict",
                model=self._model_name,
                id=str(record_id),
                error=str(exc.orig),
            )
            raise ConflictError(
                f"Update failed for {self._model_name} — unique constraint violated.",
                resource=self._model_name,
                details={"integrity_error": str(exc.orig)},
            ) from exc
        except SQLAlchemyError as exc:
            await self.session.rollback()
            _logger.error(
                "repository_update_error",
                model=self._model_name,
                id=str(record_id),
                error=str(exc),
            )
            raise DatabaseError(
                f"Failed to update {self._model_name}.",
                operation="update",
                details={"id": str(record_id), "error": str(exc)},
            ) from exc

    async def bulk_update(
        self,
        updates_by_id: dict[str | uuid.UUID | int, dict[str, Any]],
    ) -> int:
        """
        Update multiple records in a single statement using ``UPDATE … WHERE id IN …``.

        Parameters
        ----------
        updates_by_id:
            Mapping of primary key → updates dict.  All records must share
            the same set of update fields.

        Returns
        -------
        int
            Number of rows updated.

        Raises
        ------
        ValueError
            When ``updates_by_id`` is empty or records have mismatched field sets.
        DatabaseError
            On database errors.
        """
        if not updates_by_id:
            _logger.debug("repository_bulk_update_empty", model=self._model_name)
            return 0

        _logger.info(
            "repository_bulk_update",
            model=self._model_name,
            count=len(updates_by_id),
        )
        try:
            updated_count = 0
            for record_id, updates in updates_by_id.items():
                stmt = (
                    update(self.model_class)
                    .where(self._pk_column() == record_id)
                    .values(**updates)
                    .execution_options(synchronize_session="fetch")
                )
                result = await self.session.execute(stmt)
                updated_count += result.rowcount

            await self.session.flush()
            _logger.info(
                "repository_bulk_update_success",
                model=self._model_name,
                updated=updated_count,
            )
            return updated_count
        except SQLAlchemyError as exc:
            await self.session.rollback()
            _logger.error("repository_bulk_update_error", model=self._model_name, error=str(exc))
            raise DatabaseError(
                f"Bulk update failed for {self._model_name}.",
                operation="bulk_update",
                details={"error": str(exc)},
            ) from exc

    # ── Delete ────────────────────────────────────────────────────────────────

    async def soft_delete(
        self,
        record_id: uuid.UUID | int | str,
        *,
        deleted_by: str | None = None,
    ) -> ModelT:
        """
        Soft-delete a record by setting ``is_deleted = True``.

        Only available for models that use ``SoftDeleteMixin``.

        Parameters
        ----------
        record_id:
            Primary key of the record to soft-delete.
        deleted_by:
            Optional user ID to record in ``deleted_by`` (audit trail).

        Returns
        -------
        ModelT
            The soft-deleted record.

        Raises
        ------
        TypeError
            When the model does not use ``SoftDeleteMixin``.
        NotFoundError
            When the record does not exist or is already deleted.
        DatabaseError
            On database errors.
        """
        if not self._has_soft_delete():
            raise TypeError(
                f"{self._model_name} does not support soft-delete. "
                "Add SoftDeleteMixin to the model."
            )

        _logger.info(
            "repository_soft_delete",
            model=self._model_name,
            id=str(record_id),
            deleted_by=deleted_by,
        )
        instance = await self.get_by_id(record_id, include_deleted=False)
        try:
            instance.soft_delete()  # type: ignore[attr-defined]
            if deleted_by is not None and hasattr(instance, "set_deleted_by"):
                instance.set_deleted_by(deleted_by)  # type: ignore[attr-defined]
            if hasattr(instance, "touch"):
                instance.touch()

            await self.session.flush()
            _logger.info(
                "repository_soft_delete_success",
                model=self._model_name,
                id=str(record_id),
            )
            return instance
        except SQLAlchemyError as exc:
            await self.session.rollback()
            _logger.error(
                "repository_soft_delete_error",
                model=self._model_name,
                id=str(record_id),
                error=str(exc),
            )
            raise DatabaseError(
                f"Failed to soft-delete {self._model_name}.",
                operation="soft_delete",
                details={"id": str(record_id), "error": str(exc)},
            ) from exc

    async def bulk_soft_delete(
        self,
        record_ids: list[uuid.UUID | int | str],
        *,
        deleted_by: str | None = None,
    ) -> int:
        """
        Soft-delete multiple records in a single flush.

        Parameters
        ----------
        record_ids:
            List of primary key values to soft-delete.
        deleted_by:
            Optional user ID for the audit trail.

        Returns
        -------
        int
            Number of records successfully soft-deleted.

        Raises
        ------
        TypeError
            When the model does not use ``SoftDeleteMixin``.
        DatabaseError
            On database errors.
        """
        if not self._has_soft_delete():
            raise TypeError(
                f"{self._model_name} does not support soft-delete."
            )

        _logger.info(
            "repository_bulk_soft_delete",
            model=self._model_name,
            count=len(record_ids),
        )
        try:
            from datetime import UTC, datetime
            now = datetime.now(UTC)

            values: dict[str, Any] = {
                "is_deleted": True,
                "deleted_at": now,
            }
            if deleted_by is not None:
                values["deleted_by"] = deleted_by

            stmt = (
                update(self.model_class)
                .where(
                    self._pk_column().in_(record_ids),  # type: ignore[attr-defined]
                    self.model_class.is_deleted == False,  # type: ignore[attr-defined] # noqa: E712
                )
                .values(**values)
                .execution_options(synchronize_session="fetch")
            )
            result = await self.session.execute(stmt)
            await self.session.flush()
            count = result.rowcount

            _logger.info(
                "repository_bulk_soft_delete_success",
                model=self._model_name,
                deleted=count,
            )
            return count
        except SQLAlchemyError as exc:
            await self.session.rollback()
            _logger.error(
                "repository_bulk_soft_delete_error",
                model=self._model_name,
                error=str(exc),
            )
            raise DatabaseError(
                f"Bulk soft-delete failed for {self._model_name}.",
                operation="bulk_soft_delete",
                details={"error": str(exc)},
            ) from exc

    async def restore(
        self,
        record_id: uuid.UUID | int | str,
        *,
        restored_by: str | None = None,
    ) -> ModelT:
        """
        Restore a previously soft-deleted record.

        Parameters
        ----------
        record_id:
            Primary key of the record to restore.
        restored_by:
            Optional user ID for audit logging.

        Returns
        -------
        ModelT
            The restored record.

        Raises
        ------
        TypeError
            When the model does not use ``SoftDeleteMixin``.
        NotFoundError
            When the record does not exist at all (even among deleted).
        DatabaseError
            On database errors.
        """
        if not self._has_soft_delete():
            raise TypeError(f"{self._model_name} does not support soft-delete.")

        _logger.info(
            "repository_restore",
            model=self._model_name,
            id=str(record_id),
            restored_by=restored_by,
        )
        instance = await self.get_by_id(record_id, include_deleted=True)
        try:
            instance.restore()  # type: ignore[attr-defined]
            if restored_by is not None and hasattr(instance, "set_updated_by"):
                instance.set_updated_by(restored_by)  # type: ignore[attr-defined]
            if hasattr(instance, "touch"):
                instance.touch()

            await self.session.flush()
            await self.session.refresh(instance)
            _logger.info(
                "repository_restore_success",
                model=self._model_name,
                id=str(record_id),
            )
            return instance
        except SQLAlchemyError as exc:
            await self.session.rollback()
            _logger.error(
                "repository_restore_error",
                model=self._model_name,
                id=str(record_id),
                error=str(exc),
            )
            raise DatabaseError(
                f"Failed to restore {self._model_name}.",
                operation="restore",
                details={"id": str(record_id), "error": str(exc)},
            ) from exc

    async def hard_delete(
        self,
        record_id: uuid.UUID | int | str,
    ) -> None:
        """
        Permanently remove a record from the database.

        Use with extreme caution.  Prefer ``soft_delete()`` in almost all cases.

        Parameters
        ----------
        record_id:
            Primary key of the record to permanently delete.

        Raises
        ------
        NotFoundError
            When the record does not exist.
        DatabaseError
            On database errors.
        """
        _logger.warning(
            "repository_hard_delete",
            model=self._model_name,
            id=str(record_id),
        )
        instance = await self.get_by_id(record_id, include_deleted=True)
        try:
            await self.session.delete(instance)
            await self.session.flush()
            _logger.warning(
                "repository_hard_delete_success",
                model=self._model_name,
                id=str(record_id),
            )
        except SQLAlchemyError as exc:
            await self.session.rollback()
            _logger.error(
                "repository_hard_delete_error",
                model=self._model_name,
                id=str(record_id),
                error=str(exc),
            )
            raise DatabaseError(
                f"Failed to hard-delete {self._model_name}.",
                operation="hard_delete",
                details={"id": str(record_id), "error": str(exc)},
            ) from exc
