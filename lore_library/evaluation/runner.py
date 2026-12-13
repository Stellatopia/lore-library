"""Explicit non-behavior seams for the PR #49 benchmark runner scope (RUN-01..03)."""


def build_input_plan(bundle):
    """RUN-01: not implemented; explicit benchmark execution is an unapproved increment."""
    raise NotImplementedError("benchmark execution is not implemented")


def execute_input_plan(plan, endpoint, library_id, request_fn):
    """RUN-01/02: not implemented."""
    raise NotImplementedError("benchmark execution is not implemented")


def validate_endpoint(url):
    """RUN-01: not implemented."""
    raise NotImplementedError("benchmark execution is not implemented")


def run_benchmark(
    *, bundle, endpoint, library_id, capture_root, out_dir, product_revision, execute, request_fn
):
    """RUN-01: not implemented."""
    raise NotImplementedError("benchmark execution is not implemented")


def record_aborted_run(planned_cases, generation_status):
    """RUN-03: not implemented."""
    raise NotImplementedError("benchmark execution is not implemented")


def plan_case_search(question, top_k):
    """RUN-02: not implemented."""
    raise NotImplementedError("benchmark execution is not implemented")
