// Azure Container Apps + ACR for nl-to-sql-engine (azd)

// Sensitive values use configuration.secrets + secretRef (reliable; portal shows secret refs, not raw values).

// Run `azd provision` after changing env vars; `azd deploy` only updates the container image.



@description('Environment name used for resource naming (e.g. from AZURE_ENV_NAME).')

param environmentName string



@description('Azure region for all resources.')

param location string


param infrastructureSubnetId string

@description('Container image to run (set by azd deploy; default placeholder at provision).')

param containerImage string = 'mcr.microsoft.com/azuredocs/containerapps-helloworld:latest'



@description('Database connection string (ODBC).')

@secure()

param databaseUrl string = ''



@description('OpenAI or Azure OpenAI API key (primary).')

@secure()

param openaiApiKey string = ''



@description('Used if OPENAI_API_KEY is empty (some setups use only AZURE_OPENAI_API_KEY).')

@secure()

param openaiApiKeyAlt string = ''



@description('JWT secret for HS256 validation.')

@secure()

param jwtSecret string = ''



@description('JWT for browser chat UI.')

@secure()

param chatClientJwt string = ''



@description('Chat persistence DB ODBC connection string (separate from DATABASE_URL).')

@secure()

param chatDatabaseUrl string = ''



@description('SIT_MasterDB (or equivalent) ODBC connection string for row_id tenant resolution.')

@secure()

param masterDatabaseUrl string = ''



@description('API client id for machine-to-machine OAuth2-style token at POST /api/auth/token.')

param apiClientId string = ''



@description('API client secret for POST /api/auth/token (pair with apiClientId).')

@secure()

param apiClientSecret string = ''



@description('Use Azure OpenAI; set to "true" or "false".')

param useAzureOpenAi string = 'false'



@description('Azure OpenAI endpoint (when useAzureOpenAi is true).')

param azureOpenAiEndpoint string = ''



@description('Azure OpenAI deployment name.')

param azureOpenAiDeployment string = 'gpt-4o'

@description('Azure OpenAI API version.')

param azureOpenAiApiVersion string = '2024-12-01-preview'

@description('Comma-separated browser origins allowed by CORS. Leave empty for API-only deployments.')

param corsAllowOrigins string = ''

@description('Application log level.')

param logLevel string = 'INFO'

@description('Maximum rows fetched per query.')

param maxRows string = '1000'

@description('SQL query timeout in seconds.')

param queryTimeoutSeconds string = '30'

@description('Return generated SQL in API responses. Use "true" only for trusted debug environments.')

param exposeSql string = 'false'

@description('Log generated SQL. Use "true" only for trusted debug environments.')

param logSql string = 'false'



@description('Minimum replicas.')

@minValue(0)

@maxValue(10)

param minReplicas int = 1



@description('Maximum replicas.')

@minValue(1)

@maxValue(30)

param maxReplicas int = 3



var baseName = '${environmentName}-nl2sql'

var containerAppName = '${baseName}-web'

var containerAppEnvName = '${baseName}-env'

var logAnalyticsName = '${baseName}-log'

var acrName = take('${replace(baseName, '-', '')}acr', 50)

var uaiName = '${baseName}-web-identity'

var imageToUse = empty(containerImage) ? 'mcr.microsoft.com/azuredocs/containerapps-helloworld:latest' : containerImage

var effectiveOpenAiApiKey = empty(openaiApiKey) ? openaiApiKeyAlt : openaiApiKey
var effectiveUseAzureOpenAi = empty(useAzureOpenAi) ? 'false' : useAzureOpenAi
var effectiveAzureOpenAiDeployment = empty(azureOpenAiDeployment) ? 'gpt-4o' : azureOpenAiDeployment
var effectiveAzureOpenAiApiVersion = empty(azureOpenAiApiVersion) ? '2024-12-01-preview' : azureOpenAiApiVersion
var effectiveLogLevel = empty(logLevel) ? 'INFO' : logLevel
var effectiveMaxRows = empty(maxRows) ? '1000' : maxRows
var effectiveQueryTimeoutSeconds = empty(queryTimeoutSeconds) ? '30' : queryTimeoutSeconds
var effectiveExposeSql = empty(exposeSql) ? 'false' : exposeSql
var effectiveLogSql = empty(logSql) ? 'false' : logSql

var containerSecrets = concat(
  empty(databaseUrl) ? [] : [{ name: 'database-url', value: databaseUrl }],
  empty(effectiveOpenAiApiKey) ? [] : [{ name: 'openai-api-key', value: effectiveOpenAiApiKey }],
  empty(jwtSecret) ? [] : [{ name: 'jwt-secret', value: jwtSecret }],
  empty(chatClientJwt) ? [] : [{ name: 'chat-client-jwt', value: chatClientJwt }],
  empty(chatDatabaseUrl) ? [] : [{ name: 'chat-database-url', value: chatDatabaseUrl }],
  empty(masterDatabaseUrl) ? [] : [{ name: 'master-database-url', value: masterDatabaseUrl }],
  empty(apiClientSecret) ? [] : [{ name: 'api-client-secret', value: apiClientSecret }]
)

var containerEnv = concat(
  empty(databaseUrl) ? [] : [{ name: 'DATABASE_URL', secretRef: 'database-url' }],
  empty(masterDatabaseUrl) ? [] : [{ name: 'MASTER_DATABASE_URL', secretRef: 'master-database-url' }],
  empty(chatDatabaseUrl) ? [] : [{ name: 'CHAT_DATABASE_URL', secretRef: 'chat-database-url' }],
  empty(effectiveOpenAiApiKey) ? [] : [{ name: 'OPENAI_API_KEY', secretRef: 'openai-api-key' }],
  empty(jwtSecret) ? [] : [{ name: 'JWT_SECRET', secretRef: 'jwt-secret' }],
  empty(chatClientJwt) ? [] : [{ name: 'CHAT_CLIENT_JWT', secretRef: 'chat-client-jwt' }],
  empty(apiClientSecret) ? [] : [{ name: 'API_CLIENT_SECRET', secretRef: 'api-client-secret' }],
  empty(corsAllowOrigins) ? [] : [{ name: 'CORS_ALLOW_ORIGINS', value: corsAllowOrigins }],
  [
    { name: 'API_CLIENT_ID', value: apiClientId }
    { name: 'USE_AZURE_OPENAI', value: effectiveUseAzureOpenAi }
    { name: 'AZURE_OPENAI_ENDPOINT', value: azureOpenAiEndpoint }
    { name: 'AZURE_OPENAI_DEPLOYMENT', value: effectiveAzureOpenAiDeployment }
    { name: 'AZURE_OPENAI_API_VERSION', value: effectiveAzureOpenAiApiVersion }
    { name: 'LOG_LEVEL', value: effectiveLogLevel }
    { name: 'MAX_ROWS', value: effectiveMaxRows }
    { name: 'QUERY_TIMEOUT_SECONDS', value: effectiveQueryTimeoutSeconds }
    { name: 'EXPOSE_SQL', value: effectiveExposeSql }
    { name: 'LOG_SQL', value: effectiveLogSql }
  ]
)



resource logAnalytics 'Microsoft.OperationalInsights/workspaces@2022-10-01' = {

  name: logAnalyticsName

  location: location

  properties: {

    sku: { name: 'PerGB2018' }

    retentionInDays: 30

  }

}



resource acr 'Microsoft.ContainerRegistry/registries@2023-07-01' = {

  name: acrName

  location: location

  sku: { name: 'Basic' }

  properties: {

    adminUserEnabled: false

  }

}



resource containerAppEnv 'Microsoft.App/managedEnvironments@2023-05-01' = {

  name: containerAppEnvName

  location: location

  properties: {

    appLogsConfiguration: {

      destination: 'log-analytics'

      logAnalyticsConfiguration: {

        customerId: logAnalytics.properties.customerId

        sharedKey: logAnalytics.listKeys().primarySharedKey

      }

    }

    vnetConfiguration: {
      infrastructureSubnetId: infrastructureSubnetId
    }

  }

}



resource userIdentity 'Microsoft.ManagedIdentity/userAssignedIdentities@2023-01-31' = {

  name: uaiName

  location: location

}



var acrPullRoleId = subscriptionResourceId('Microsoft.Authorization/roleDefinitions', '7f951dda-4ed3-4680-a7ca-43fe172d538d')

resource acrRoleAssignment 'Microsoft.Authorization/roleAssignments@2022-04-01' = {

  name: guid(acr.id, userIdentity.id, acrPullRoleId)

  scope: acr

  properties: {

    roleDefinitionId: acrPullRoleId

    principalId: userIdentity.properties.principalId

    principalType: 'ServicePrincipal'

  }

}



resource containerApp 'Microsoft.App/containerApps@2023-05-01' = {

  name: containerAppName

  location: location

  tags: {

    'azd-env-name': environmentName

    'azd-service-name': 'web'

  }

  identity: {

    type: 'UserAssigned'

    userAssignedIdentities: {

      '${userIdentity.id}': {}

    }

  }

  properties: {

    managedEnvironmentId: containerAppEnv.id

    configuration: {

      ingress: {

        external: true

        targetPort: 8000

        allowInsecure: false

        traffic: [{ latestRevision: true, weight: 100 }]

      }

      registries: [

        {

          server: acr.properties.loginServer

          identity: userIdentity.id

        }

      ]

      secrets: containerSecrets

    }

    template: {

      containers: [

        {

          name: 'web'

          image: imageToUse

          resources: { cpu: json('0.5'), memory: '1Gi' }

          env: containerEnv

          probes: [

            {

              type: 'Liveness'

              httpGet: { path: '/health', port: 8000 }

              initialDelaySeconds: 10

              periodSeconds: 10

            }

          ]

        }

      ]

      scale: {

        minReplicas: minReplicas

        maxReplicas: maxReplicas

        rules: [{ name: 'http-scaling', http: { metadata: { concurrentRequests: '10' } } }]

      }

    }

  }

}



output AZURE_CONTAINER_REGISTRY_NAME string = acr.name

output AZURE_CONTAINER_APP_ENVIRONMENT_NAME string = containerAppEnv.name

output AZURE_CONTAINER_APP_NAME string = containerApp.name

output CONTAINER_APP_HOST string = containerApp.properties.configuration.ingress.fqdn

output CONTAINER_APP_URL string = 'https://${containerApp.properties.configuration.ingress.fqdn}'

