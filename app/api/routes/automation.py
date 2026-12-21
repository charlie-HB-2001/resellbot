"""Capital, tareas programadas y pausa general."""

from __future__ import annotations

from fastapi import APIRouter, Request

from app.api.deps import SessionDep, SettingsDep, TasksDep
from app.api.schemas import CapitalOut, PausedIn, SystemOut, TaskOut, TaskOutcomeOut
from app.application import flags, task_runner
from app.application.capital import capital_status

router = APIRouter(tags=["automatización"])


@router.get("/capital")
def capital(session: SessionDep, settings: SettingsDep) -> CapitalOut:
    status = capital_status(session, settings.capital, simulation=settings.simulation_mode)
    return CapitalOut(
        simulation_mode=settings.simulation_mode,
        total_budget_minor=status.limits.total_budget_minor,
        reserve_minor=status.limits.reserve_minor,
        committed_minor=status.committed_minor,
        available_minor=status.available_minor,
        other_currencies=list(status.other_currencies),
        integrity_error=status.integrity_error,
    )


@router.get("/system")
def system(session: SessionDep, settings: SettingsDep, tasks: TasksDep) -> SystemOut:
    """Situación de las tareas y del programador."""
    return SystemOut(
        simulation_mode=settings.simulation_mode,
        scheduler_running=flags.active_worker(session) is not None,
        paused=flags.is_paused(session),
        telegram_blocked=flags.telegram_block(session),
        tasks=[
            TaskOut(
                title=tasks[state.key].title,
                critical=tasks[state.key].critical,
                **{
                    name: getattr(state, name)
                    for name in TaskOut.model_fields
                    if name not in ("title", "critical")
                },
            )
            for state in task_runner.list_states(session, tasks)
        ],
    )


@router.put("/system/paused")
def set_paused(body: PausedIn, session: SessionDep) -> dict[str, bool]:
    """Pausa o reanuda todas las tareas no críticas."""
    flags.set_paused(session, body.paused)
    session.commit()
    return {"paused": body.paused}


@router.post("/system/telegram/resume")
def resume_telegram(session: SessionDep) -> dict[str, None]:
    """Vuelve a usar Telegram tras corregir el token o el chat."""
    flags.unblock_telegram(session)
    session.commit()
    return {"telegram_blocked": None}


@router.put("/system/tasks/{key}/paused")
def set_task_paused(
    key: str, body: PausedIn, session: SessionDep, tasks: TasksDep
) -> dict[str, bool]:
    task_runner.find_task(tasks, key)
    task_runner.list_states(session, tasks)
    task_runner.set_task_paused(session, key, body.paused)
    return {"paused": body.paused}


@router.post("/system/tasks/{key}/run", response_model=TaskOutcomeOut)
def run_task(key: str, request: Request, tasks: TasksDep):
    """Ejecuta una tarea ahora, salvo que esté pausada o ya en marcha."""
    return task_runner.run_task(
        request.app.state.session_factory, task_runner.find_task(tasks, key)
    )
