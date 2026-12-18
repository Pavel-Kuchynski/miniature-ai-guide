"""WebSocket API stack: the open and close connection Lambdas."""

from pathlib import Path
from typing import Any

import aws_cdk as cdk
from aws_cdk import aws_apigatewayv2 as apigatewayv2
from aws_cdk import aws_apigatewayv2_integrations as integrations
from aws_cdk import aws_dynamodb as dynamodb
from aws_cdk import aws_iam as iam
from aws_cdk import aws_logs as logs

from access_logs import enable_access_logs
from constructs import Construct
from constructs.python_lambda import PythonLambda

__all__ = ["WebSocketApiStack"]

BACKEND_DIR = Path(__file__).resolve().parent.parent / "backend"

# GSI on the jobs table that `close_connection` queries by connectionId.
CONNECTION_ID_INDEX_NAME = "connectionId-index"


class WebSocketApiStack(cdk.Stack):
    """The connect/disconnect Lambdas of the WebSocket and the API in front of them.

    The functions run the code of `backend/open_connection` and
    `backend/close_connection`. Each role holds only the actions its
    handler calls. `open_connection` validates the Cognito JWT itself,
    so the routes have no authorizer.

    Attributes:
        web_socket_api: The WebSocket API; `api_id` builds the
            `execute-api` ARNs of other stacks.
        stage: The one stage of the API; `stage_name` and `url` are
            for other stacks.
    """

    def __init__(
        self,
        scope: Construct,
        construct_id: str,
        *,
        name_prefix: str,
        stage_name: str,
        cognito_user_pool_id: str,
        cognito_client_id: str,
        jobs_table: dynamodb.ITable,
        log_group: logs.ILogGroup,
        log_level: str,
        **kwargs: Any,
    ) -> None:
        """Create the stack.

        Args:
            scope: The parent construct.
            construct_id: The stack id.
            name_prefix: Prefix of the API name (stage included).
            stage_name: Name of the one API stage, the last part of the
                API URL.
            cognito_user_pool_id: ID of the user pool whose tokens
                `open_connection` accepts, in the `<region>_<id>` form.
            cognito_client_id: App client ID, the `aud` of the ID token.
            jobs_table: The jobs table of the foundation stack.
            log_group: The shared log group of the foundation stack
                that all functions write to.
            log_level: Value of `LOG_LEVEL` for every function.
            **kwargs: Passed on to `cdk.Stack`.
        """
        super().__init__(scope, construct_id, **kwargs)
        self._jobs_table = jobs_table
        self._log_group = log_group
        self._log_level = log_level
        # The pool ID starts with the region of the pool, which need
        # not be the region of this stack.
        cognito_region = cognito_user_pool_id.split("_", 1)[0]
        self.open_connection = self._create_open_connection(
            cognito_region=cognito_region,
            cognito_user_pool_id=cognito_user_pool_id,
            cognito_client_id=cognito_client_id,
        )
        self.close_connection = self._create_close_connection()
        self.web_socket_api, self.stage = self._create_api(
            name_prefix=name_prefix, stage_name=stage_name
        )

    def _create_open_connection(
        self,
        *,
        cognito_region: str,
        cognito_user_pool_id: str,
        cognito_client_id: str,
    ) -> PythonLambda:
        """Create the function that handles the `$connect` route."""
        function = PythonLambda(
            self,
            "OpenConnection",
            log_group=self._log_group,
            log_level=self._log_level,
            source_dir=BACKEND_DIR / "open_connection",
            environment={
                "COGNITO_REGION": cognito_region,
                "COGNITO_USER_POOL_ID": cognito_user_pool_id,
                "COGNITO_CLIENT_ID": cognito_client_id,
                "JOBS_TABLE_NAME": self._jobs_table.table_name,
            },
        )
        function.role.add_to_policy(
            iam.PolicyStatement(
                actions=["dynamodb:UpdateItem"],
                resources=[self._jobs_table.table_arn],
            )
        )
        return function

    def _create_close_connection(self) -> PythonLambda:
        """Create the function that handles the `$disconnect` route."""
        function = PythonLambda(
            self,
            "CloseConnection",
            log_group=self._log_group,
            log_level=self._log_level,
            source_dir=BACKEND_DIR / "close_connection",
            environment={
                "JOBS_TABLE_NAME": self._jobs_table.table_name,
            },
        )
        connection_id_index_arn = (
            f"{self._jobs_table.table_arn}/index/"
            f"{CONNECTION_ID_INDEX_NAME}"
        )
        function.role.add_to_policy(
            iam.PolicyStatement(
                actions=["dynamodb:Query"],
                resources=[connection_id_index_arn],
            )
        )
        function.role.add_to_policy(
            iam.PolicyStatement(
                actions=["dynamodb:UpdateItem"],
                resources=[self._jobs_table.table_arn],
            )
        )
        return function

    def _create_api(
        self, *, name_prefix: str, stage_name: str
    ) -> tuple[apigatewayv2.WebSocketApi, apigatewayv2.WebSocketStage]:
        """Create the WebSocket API, its one stage and the output.

        Returns:
            The API and its stage.
        """
        api = apigatewayv2.WebSocketApi(
            self,
            "WebSocketApi",
            api_name=f"{name_prefix}-websocket-api",
            connect_route_options=apigatewayv2.WebSocketRouteOptions(
                integration=integrations.WebSocketLambdaIntegration(
                    "OpenConnectionIntegration",
                    self.open_connection.function,
                )
            ),
            disconnect_route_options=apigatewayv2.WebSocketRouteOptions(
                integration=integrations.WebSocketLambdaIntegration(
                    "CloseConnectionIntegration",
                    self.close_connection.function,
                )
            ),
        )
        stage = apigatewayv2.WebSocketStage(
            self,
            "Stage",
            web_socket_api=api,
            stage_name=stage_name,
            auto_deploy=True,
        )
        enable_access_logs(self, stage)
        cdk.CfnOutput(self, "WebSocketApiUrl", value=stage.url)
        return api, stage
