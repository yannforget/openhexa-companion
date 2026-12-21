# MCP tool reference

Summary of every tool exposed by the Companion MCP server. Direct tools are read-only;
only `openhexa_request_cli_write_session` is write-annotated so clients prompt for
approval before minting a `hexa` write session.

Every tool except `openhexa_list_workspaces` takes a required `workspace` slug.
Required arguments below are marked with `*`. See [Access and permissions](access.md)
and [MCP](mcp.md) for how access works.

- [Workspaces](#workspaces)
- [Files](#files)
- [CLI sessions](#cli-sessions)
- [Datasets](#datasets)
- [Database and saved queries](#database-and-saved-queries)
- [Pipelines and runs](#pipelines-and-runs)

## Workspaces

| Tool | Description | Arguments |
| --- | --- | --- |
| `openhexa_list_workspaces` | List workspaces this server can access | |
| `openhexa_get_workspace` | Read workspace name, Docker image, and homepage | |
| `openhexa_search` | Search datasets, pipelines, webapps, saved queries, and tables | `query`, `types`, `limit` |

## Files

| Tool | Description | Arguments |
| --- | --- | --- |
| `openhexa_list_files` | List files and directories at one directory level | `directory`, `limit` |
| `openhexa_read_file` | Read a small UTF-8 text file (up to 50 KB) | `path*`, `max_bytes` |

## CLI sessions

| Tool | Description | Arguments |
| --- | --- | --- |
| `openhexa_create_cli_session` | Mint a short-lived read-only `hexa` session for a shell sandbox | |
| `openhexa_request_cli_write_session` *(write)* | Mint a `builder` or `full` `hexa` session after user approval | `reason*`, `level` |

## Datasets

| Tool | Description | Arguments |
| --- | --- | --- |
| `openhexa_list_datasets` | List workspace and shared datasets | `limit` |
| `openhexa_get_dataset` | Read description, attributes, versions, and README | `dataset*`, `version`, `version_limit` |
| `openhexa_list_dataset_files` | List files in a dataset version with size and type | `dataset*`, `version`, `limit` |
| `openhexa_get_dataset_file_urls` | Get signed download URLs for files in a dataset version | `dataset*`, `version`, `paths`, `limit` |

## Database and saved queries

| Tool | Description | Arguments |
| --- | --- | --- |
| `openhexa_list_database_tables` | List PostgreSQL tables with row counts | `limit` |
| `openhexa_get_database_table` | Read columns, PostgreSQL types, and row count of a table | `table*` |
| `openhexa_query_database` | Run a read-only SQL query on the workspace database | `sql*`, `max_rows` |
| `openhexa_list_saved_queries` | List saved Data Studio queries (without SQL) | `search` |
| `openhexa_get_saved_query` | Read a saved Data Studio query with its SQL | `query*` |

## Pipelines and runs

| Tool | Description | Arguments |
| --- | --- | --- |
| `openhexa_list_pipelines` | List pipelines with description and schedule | `last_run_status`, `limit` |
| `openhexa_get_pipeline` | Read a pipeline version, its parameters, and version list | `pipeline*`, `version`, `version_limit` |
| `openhexa_list_pipeline_runs` | List runs of a pipeline, newest first | `pipeline*`, `limit` |
| `openhexa_get_pipeline_run` | Read run status, parameters, messages, and outputs | `run*`, `message_limit` |
| `openhexa_get_pipeline_run_logs` | Read process logs of a pipeline run | `run*`, `offset`, `length` |
| `openhexa_get_pipeline_source` | Read source code of a pipeline version | `pipeline*`, `version`, `path` |
