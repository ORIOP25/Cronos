from typing import Any

from app.core.subject_blocks import BLOCK_ERROR_MESSAGES
from app.scheduler.domain.school_rules import RULE_ERROR_MESSAGES

# Only these messages can cross the API boundary.  Exception text and provider
# responses are diagnostics, never presentation data.
PUBLIC_ERROR_CATALOG: dict[str, dict[str, Any]] = {
    "authentication_required": {
        "message": "A sua sessão terminou. Entre novamente.",
        "retryable": True,
    },
    "access_forbidden": {
        "message": "Não tem permissão para realizar esta ação.",
    },
    "resource_not_found": {"message": "O recurso pedido não foi encontrado."},
    "conflict": {"message": "Não foi possível concluir a operação porque os dados mudaram."},
    "resource_in_use": {
        "message": "Este recurso está a ser utilizado no horário atual. Remova ou republique o horário primeiro.",
    },
    "validation_error": {"message": "Reveja os dados indicados e tente novamente."},
    "role_type_not_found": {
        "message": "Não existe um tipo de cargo ativo para uma das colunas de cargos da DSD.",
    },
    "schedule_priorities_invalid": {
        "message": "Escolha um nível de 0 a 4 em cada critério.",
    },
    "settings_not_found": {"message": "Configurações da escola não encontradas"},
    "lesson_approvals_pending": {
        "message": "Há aulas à espera de aprovação. Decida-as antes de desligar esta opção.",
    },
    "lesson_approval_requires_logs": {
        "message": "Ligue primeiro os sumários para ligar a aprovação de aulas.",
    },
    "lesson_logs_disabled": {
        "message": "Os sumários estão desligados nesta escola. Esta aula não se regista no Cronos.",
    },
    "lesson_credit_confirmation_required": {
        "message": (
            "Existem aulas passadas sem registo que vão contar automaticamente "
            "ao desligar os sumários. Confirme para continuar."
        ),
    },
    "lesson_approved": {
        "message": "Esta aula já foi aprovada. Peça ao administrador para a corrigir.",
    },
    "lesson_counted": {
        "message": "Esta aula já conta. Peça ao administrador para a corrigir.",
    },
    "lesson_edit_no_schedule": {"message": "Ainda não há um horário publicado para mudar."},
    "lesson_edit_unavailable": {
        "message": "O horário publicado não pode ser mudado agora. Reveja a preparação do ano letivo.",
    },
    "lesson_edit_refused": {"message": "A aula não pode ficar aí. Nada foi mudado."},
    "lesson_edit_locked": {"message": "Esta aula não pode ser mudada à mão."},
    "lesson_edit_same_place": {"message": "A aula já está nessa hora e nessa sala."},
    "lesson_edit_not_last": {
        "message": "Só a última mudança de cada aula do horário atual pode ser desfeita.",
    },
    "lesson_changed": {
        "message": "Esta aula mudou entretanto. Veja onde está agora e tente novamente.",
    },
    "public_timetable_unavailable": {"message": "Este link não está disponível."},
    "public_class_not_found": {"message": "Esta turma não existe neste horário."},
    "free_rooms_unavailable": {"message": "Este link não está disponível."},
    "free_rooms_day_outside": {"message": "Escolha um dia de hoje a 14 dias."},
    "bad_request": {"message": "Não foi possível processar o pedido."},
    "course_has_classes": {"message": "Apague primeiro as turmas deste curso."},
    "grid_regeneration_blocked": {
        "message": (
            "Não é possível regenerar a grelha enquanto existirem horários, rascunhos "
            "ou registos operacionais. Se pretende apagar esses dados, use “Período "
            "Letivo > Recomeçar Ano Letivo” e confirme a operação antes de tentar novamente."
        ),
    },
    "external_code_in_use": {
        "message": "Este código do eSchooling já está a ser usado por outra turma ou sala.",
    },
    "room_type_name_taken": {"message": "Já existe um tipo de sala com este nome."},
    "room_type_fixed": {
        "message": "O tipo Normal é fixo: não pode mudar de nome nem ser removido.",
    },
    "role_type_fixed": {
        "message": "Os tipos de cargo do sistema não podem ser alterados nem removidos.",
    },
    "role_type_name_taken": {"message": "Já existe um tipo de cargo com este nome."},
    "role_type_code_taken": {"message": "Já existe um tipo de cargo com este código."},
    "MEETING_CONFIRMATION_REQUIRED": {
        "message": "A reunião ocupa aulas publicadas. Pré-visualize e confirme a alteração.",
    },
    "MEETING_STALE": {
        "message": (
            "As aulas afetadas mudaram desde a pré-visualização. Repita a pré-visualização."
        ),
    },
    "MEETING_INVALID": {"message": "Verifique os dados da reunião e tente novamente."},
    **{
        f"SCHOOL_RULE_{code}": {"message": message} for code, message in RULE_ERROR_MESSAGES.items()
    },
    "SCHOOL_RULE_ASSIGNMENT_REQUIRED": {
        "message": (
            "O professor não dá estas aulas. Confirme o professor, a disciplina e as turmas, "
            "ou atribua-lhe primeiro a disciplina na turma."
        ),
    },
    "SCHOOL_RULE_NO_SLOT": {
        "message": "Nenhum tempo da grelha cabe entre estas horas. Ajuste as horas ou os dias."
    },
    "SCHOOL_RULE_PLACE_WITHOUT_ROOM": {
        "message": "Este local ainda não tem nenhuma sala. Crie uma sala neste local em Salas."
    },
    "SCHOOL_RULE_TARGETS_MISSING": {
        "message": "Falta um destinatário da regra. Edite-a e guarde antes de a ligar.",
    },
    "SCHOOL_RULE_SWAP_DAY_BUILDING_WITHOUT_GRID": {
        "message": (
            "Este edifício não tem grelha própria, por isso não há marcas para trocar. "
            "Retire o edifício da regra."
        ),
    },
    **{code: {"message": message} for code, message in BLOCK_ERROR_MESSAGES.items()},
    "building_code_taken": {"message": "Já existe um edifício com este código."},
    "building_name_taken": {"message": "Já existe um edifício com este nome."},
    "building_last": {"message": "A escola tem de manter pelo menos um edifício."},
    "building_day_overlap": {
        "message": (
            "Já existe outro horário de edifício para esta turma e dia da semana neste período."
        ),
    },
    "home_room_capacity": {
        "message": "A sala da turma não tem lugares para todos os alunos da turma.",
    },
    "too_many_requests": {
        "message": "Foram efetuadas demasiadas tentativas. Aguarde e tente novamente.",
        "retryable": True,
    },
    "service_unavailable": {
        "message": "O serviço está temporariamente indisponível. Tente novamente.",
        "retryable": True,
    },
    "unexpected_error": {
        "message": "Ocorreu um erro inesperado. Tente novamente.",
        "retryable": True,
        "support_required": True,
    },
    "request_body_too_large": {
        "message": "O pedido excede o limite permitido.",
    },
    "TEACHER_PRESENCE_IMPOSSIBLE": {
        "message": (
            "O mínimo de presença de um professor não cabe em nenhum dia disponível. "
            "Reveja o mínimo, o furo máximo ou a disponibilidade na Equipa."
        ),
    },
    "NO_ELIGIBLE_ROOM": {
        "message": (
            "Existem turmas sem sala compatível com o tipo e a lotação. "
            "Corrija as salas e volte a tentar."
        ),
    },
    "generation_dispatch_failed": {
        "message": "Não foi possível iniciar a geração do horário. Tente novamente.",
        "retryable": True,
    },
    "scheduler_state_not_configured": {
        "message": "A configuração do horário ainda não está completa.",
    },
    "pending_draft_replacement_required": {
        "message": "Já existe um rascunho pendente. Confirme a substituição para continuar.",
    },
    "teacher_competency_missing": {
        "message": "O professor não tem competência para lecionar esta disciplina.",
    },
    "teacher_inactive": {
        "message": "O professor não está ativo na escola e não pode ficar com este módulo.",
    },
    "module_hours_below_given": {
        "message": "As horas do módulo não podem ser inferiores às horas já dadas na turma.",
    },
    "module_order_invalid": {
        "message": "A ordem dos módulos da turma tem de ser indicada em todos ou em nenhum, sem repetições.",
    },
    "joint_module_values_differ": {
        "message": "Um módulo em aula conjunta tem de ter o mesmo professor e as mesmas horas em todas as turmas.",
    },
    "group_room_too_small": {
        "message": "A sala não tem lugares para todos os alunos do grupo.",
    },
    "group_too_many_students": {
        "message": "O grupo não pode ter mais alunos de uma turma do que a turma tem.",
    },
    "group_subject_missing": {
        "message": "Para ligar uma turma à disciplina, o grupo e a turma têm de ter essa disciplina.",
    },
    "group_impossible": {
        "message": "Este grupo é impossível: o mesmo professor teria de estar em dois sítios ao mesmo tempo.",
    },
    "group_name_exists": {"message": "Já existe um grupo com este nome."},
    "duplicate_timeslot": {
        "message": "A disponibilidade contém um horário duplicado.",
    },
    "publication_not_enabled": {
        "message": "Ligue primeiro a opção Publicar por períodos.",
    },
    "publication_no_schedule": {"message": "Aprove primeiro um horário."},
    "publication_proposal_pending": {"message": "Aprove ou rejeite primeiro a proposta."},
    "publication_generation_active": {"message": "Aguarde que a geração termine."},
    "publication_week_started": {"message": "Esta semana já começou."},
    "publication_date_out_of_range": {
        "message": "Escolha uma data dentro do período permitido.",
    },
    "publication_conflict": {
        "message": "O último dia publicado mudou entretanto. Atualize e tente novamente.",
    },
    "export_busy": {"message": "Tente dentro de momentos.", "retryable": True},
    "export_no_lessons": {"message": "Não há aulas nessas datas."},
    "eschooling_disabled": {
        "message": "Ligue primeiro a opção de passar horários para o eSchooling.",
    },
    "eschooling_missing_codes": {
        "message": "Há códigos em falta. Preencha-os antes de marcar como passado.",
    },
    "proposal_preview_forbidden": {"message": "Só a direção pode ver a proposta pendente."},
    "proposal_not_found": {"message": "Proposta não encontrada."},
    "INTERNSHIP_FLOW_INVALID": {
        "message": "Verifique o ano letivo, as datas e se selecionou apenas turmas ativas da escola."
    },
    "FOUNDATION_DRAFT_VERSION_CONFLICT": {
        "message": "O rascunho foi alterado por outro administrador. Atualize e tente novamente.",
        "retryable": True,
    },
    "FOUNDATION_ALREADY_COMPLETED": {
        "message": "A configuração inicial desta escola já foi concluída.",
    },
    "FOUNDATION_INCOMPLETE": {
        "message": "Conclua os dados obrigatórios antes de terminar a configuração.",
    },
    "HOLIDAY_SYNC_FAILED": {
        "message": "Não foi possível sincronizar os feriados. Tente novamente.",
        "retryable": True,
    },
    "CLERK_DIRECTORY_UNAVAILABLE": {
        "message": "Não foi possível confirmar os dados da sessão. Tente novamente.",
        "retryable": True,
    },
    "ACTIVE_ORGANIZATION_REQUIRED": {
        "message": "Selecione uma organização antes de continuar.",
    },
    "ACTIVE_ORGANIZATION_ACCESS_DENIED": {
        "message": "Não tem acesso à organização selecionada.",
    },
    "CANCELED": {
        "message": "A geração foi cancelada. Pode iniciar uma nova geração.",
        "retryable": True,
    },
    "TIMED_OUT": {
        "message": "A geração demorou demasiado tempo. Os dados e o horário aprovado foram preservados.",
        "retryable": True,
    },
    "NO_VALID_OUTPUT": {
        "message": "As restrições atuais não permitiram gerar um horário válido. Reveja a disponibilidade e as regras.",
    },
    "FAILED_VALIDATION": {
        "message": "O rascunho gerado foi rejeitado antes da publicação. Reveja a configuração e tente novamente.",
    },
    "SYSTEM_ERROR": {
        "message": "Ocorreu um problema inesperado durante a geração. Tente novamente.",
        "retryable": True,
        "support_required": True,
    },
    "DISPATCH_STALLED": {
        "message": "A geração não chegou ao serviço de execução. Tente novamente.",
        "retryable": True,
        "support_required": True,
    },
    "WORKER_STALLED": {
        "message": "A execução da geração foi interrompida. Tente novamente.",
        "retryable": True,
        "support_required": True,
    },
    "member_sync_error": {
        "message": "A sincronização do acesso está pendente. Tente novamente dentro de instantes.",
        "retryable": True,
        "support_required": True,
    },
    "process_number_in_use": {"message": "Já existe um professor com este número de processo."},
    "process_number_required": {
        "message": "Um professor sem email precisa de número de processo.",
    },
    "member_email_required": {
        "message": "Indique o email do professor para lhe dar acesso à aplicação.",
    },
    "invitation_delivery_failed": {
        "message": "Não foi possível enviar o convite. Tente novamente dentro de instantes.",
        "retryable": True,
    },
    "contact_delivery_unavailable": {
        "message": "Não foi possível enviar a mensagem. Tente novamente dentro de instantes.",
        "retryable": True,
    },
    "turnstile_rejected": {"message": "A verificação anti-spam não foi aceite."},
    "turnstile_unavailable": {
        "message": "Não foi possível validar o pedido neste momento.",
        "retryable": True,
    },
}
