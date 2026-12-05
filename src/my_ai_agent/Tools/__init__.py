from .file_tools import (
    edit_file,
    find_files,
    list_directory,
    read_file,
    search_text,
    write_file,
)
from .math_tools import math_compute
from .shell_tools import execute_shell
from .task_tools import execute_python, job_cancel, job_output, job_start, sleep
from .web_tools import web_fetch, web_search
from .http_tools import http_request
from .system_tools import (
    get_current_time,
    get_system_info,
    multiply,

)
TOOLS = [
    web_search,
    web_fetch,
    http_request,
    execute_shell,
    job_start,
    job_output,
    job_cancel,
    sleep,
    execute_python,
    math_compute,
    list_directory,
    find_files,
    search_text,
    read_file,
    write_file,
    edit_file,
    get_current_time,
    get_system_info,
    multiply,
]
