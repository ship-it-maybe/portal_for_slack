"""Shared Slack action, block and callback identifiers."""

CREATE_REQUEST_BUTTON = "create_request_btn"
CANCEL_REQUEST_BUTTON = "cancel_request_btn"

CREATE_REQUEST_MODAL = "create_request_modal"
CREATE_ZONE_BLOCK = "zone_block"
CREATE_ZONE_ACTION = "zone_select"
CREATE_OTDEL_BLOCK = "otdel_block"
CREATE_OTDEL_ACTION = "otdel_select"
CREATE_DETAILS_BLOCK = "details_block"
CREATE_DETAILS_ACTION = "details_input"
CREATE_URGENT_BLOCK = "urgent_block"
CREATE_URGENT_ACTION = "urgent_checkbox"
CREATE_MODAL_BACK_ACTION = "create_modal_back_btn"

# Two-step intake wizard — step 1 (path) and step 2 (domain of that path).
# Replaces the same view via response_action="update", without
# views_push/new view stacks.
INTAKE_PATH_MODAL = "intake_path_modal"
INTAKE_PATH_BLOCK = "intake_path_block"
INTAKE_PATH_ACTION = "intake_path_select"
INTAKE_PATH_BACK_ACTION = "intake_path_back_btn"
INTAKE_ZONE_MODAL = "intake_zone_modal"
INTAKE_ZONE_BLOCK = "intake_zone_block"
INTAKE_ZONE_ACTION = "intake_zone_select"
INTAKE_ZONE_BACK_ACTION = "intake_zone_back_btn"

ANSWER_REQUEST_BUTTON = "answer_request_btn"
MARK_ANSWERED_BUTTON = "mark_answered_btn"
REOPEN_REQUEST_BUTTON = "reopen_request_btn"
CLARIFY_REQUEST_BUTTON = "clarify_request_btn"
CLOSE_REQUEST_BUTTON = "close_request_btn"

ANSWER_REQUEST_MODAL = "answer_request_modal"
CLARIFY_REQUEST_MODAL = "clarify_request_modal"
CLARIFY_TEXT_BLOCK = "clarify_text_block"
CLARIFY_TEXT_ACTION = "clarify_text_input"
CLARIFY_FILES_BLOCK = "clarify_files_block"
CLARIFY_FILES_ACTION = "clarify_files_checkbox"
ANSWER_TEXT_BLOCK = "answer_text_block"
ANSWER_TEXT_ACTION = "answer_text_input"
ANSWER_ANON_BLOCK = "answer_anon_block"
ANSWER_ANON_ACTION = "answer_anon_checkbox"
# Attachment selection for forwarding to the source thread when answering.
ANSWER_FILES_BLOCK = "answer_files_block"
ANSWER_FILES_ACTION = "answer_files_checkbox"

# Versioned controls on requests that track an explicit solution.
RESOLVE_BUTTON = "resolve_request"
PROGRESS_BUTTON = "request_progress"
REQUEST_TOOLS = "request_tools"
ACCEPT_HANDOVER_BUTTON = "accept_handover"
RETURN_BUTTON = "return_request"
RESOLUTION_MODAL = "resolution_modal"
