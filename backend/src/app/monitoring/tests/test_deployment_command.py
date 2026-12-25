from __future__ import annotations

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import connection
from django.utils import timezone

from app.monitoring.models import OperationalCheckState


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("fail", [False, True])
def test_deployment_check_preserves_existing_data(
    fail: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    now = timezone.now()
    original = OperationalCheckState.objects.create(
        key="existing-state",
        label="Existing state",
        status=OperationalCheckState.Status.HEALTHY,
        message="preserve",
        checked_at=now,
        changed_at=now,
    )
    get = OperationalCheckState.objects.get

    def retrieve(*, pk: int) -> OperationalCheckState:
        assert connection.in_atomic_block
        return original if fail else get(pk=pk)

    monkeypatch.setattr(OperationalCheckState.objects, "get", retrieve)
    if fail:
        with pytest.raises(CommandError, match="write/read failed"):
            call_command("test_deployment")
    else:
        assert call_command("test_deployment") == "Application database write/read passed"
    assert list(OperationalCheckState.objects.values_list("key", "message")) == [
        ("existing-state", "preserve")
    ]
