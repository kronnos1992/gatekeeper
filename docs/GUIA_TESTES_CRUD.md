# Guia de preparação e execução de testes CRUD

## Situação observada no Gatekeeper

- O Gatekeeper tem CRUD para as suas próprias execuções: cria uma execução com `POST /api/runs`, consulta/lista-a, actualiza o estado durante o processamento e elimina-a com `DELETE /api/runs/{id}`. Há testes automatizados para estes fluxos em `tests/test_api.py` e `tests/test_storage.py`.
- Para o sistema-alvo, a descoberta de módulos pode gerar casos de criação e actualização; o agente também consegue observar/listar dados e executar chamadas API. A criação e a actualização só são tentadas pelo agente quando este está activo e existe uma configuração LLM disponível.
- A geração automática não cria, por si só, um caso de eliminação para cada módulo. Um caso de eliminação deve vir dos requisitos ou ser preparado explicitamente, e só deve ser executado num ambiente de teste com dados identificáveis.
- As mutações do sistema-alvo estão activadas por predefinição (`allow_mutations: true`). Com mutações desactivadas, o agente não submete formulários nem executa `POST`, `PUT`, `PATCH` ou `DELETE`; operações que dependam disso podem ficar `UNVERIFIABLE`.
- Nesta cópia do repositório só foi encontrada a documentação `README.md`; os PDFs de requisitos e o relatório de referência não estão disponíveis. Portanto, este guia é um procedimento, não uma análise dos requisitos concretos.

## Antes de começar

1. Reunir os PDFs completos de requisitos e do relatório de referência, incluindo anexos, versões e data. Confirmar que pertencem ao mesmo sistema e à mesma versão.
2. Identificar o ambiente-alvo e confirmar autorização para testar. Preferir staging ou uma base de dados isolada; não executar mutações em produção.
3. Preparar configuração de acesso do Gatekeeper para esse ambiente, utilizador de teste e, se necessário, acesso à API. Guardar credenciais fora dos documentos e do repositório.
4. Decidir se o ensaio pode alterar dados. Para CRUD efectivo, usar um ambiente descartável e mutações activadas; para leitura apenas, desactivá-las e marcar limitações no resultado.

## Leitura e preparação dos documentos

Antes de iniciar uma execução no Gatekeeper, ler os dois documentos integralmente, página a página. Não inferir requisitos a partir apenas do resumo ou das conclusões do relatório.

1. Extrair dos requisitos cada entidade/módulo, operação (criar, consultar, actualizar, eliminar), campos obrigatórios, validações, permissões, pré-condições e resultado esperado.
2. Do relatório, registar versão do sistema, ambiente, testes já executados, resultados, evidências, defeitos conhecidos e limitações. Tratar resultados anteriores como contexto, não como prova do estado actual.
3. Comparar ambos e anotar requisitos sem cobertura, discrepâncias, resultados antigos que precisam de revalidação e pré-requisitos em falta.
4. Criar uma matriz antes de testar:

   | ID | Requisito/página | Entidade | Operação | Pré-condições e dados | Resultado esperado | Evidência necessária | Risco |
   | --- | --- | --- | --- | --- | --- | --- | --- |

5. Para cada entidade aplicável, preparar casos separados de criar, consultar, actualizar e eliminar. Se uma operação não for exigida ou não for segura/executável, assinalar a razão em vez de a presumir aprovada.
6. Rever a matriz e os dados de teste antes da execução. Distinguir claramente passos propostos pelo agente de critérios realmente presentes nos documentos.

## Passo a passo para cada caso CRUD

1. **Criar:** usar dados únicos e claramente identificáveis; submeter; confirmar sucesso e localizar o registo criado.
2. **Consultar (Read):** procurar o registo pela chave/identificador e confirmar os campos relevantes, não apenas a presença da página ou da listagem.
3. **Actualizar:** alterar um campo permitido; guardar; voltar a consultar e confirmar que o novo valor persistiu e que campos não alterados continuam correctos.
4. **Eliminar:** eliminar apenas o registo de teste criado para este caso; confirmar que deixou de aparecer e que a consulta/API devolve o resultado esperado. Não usar registos preexistentes.
5. Registar para cada passo o resultado observado, timestamp, identificador do registo e evidência disponível (captura, resposta da API ou relatório). Não declarar `PASS` só porque a página abriu ou o botão foi clicado.
6. Se uma mutação falhar, preservar a mensagem e o estado observado; não repetir cegamente para evitar duplicados ou alterações adicionais.

## Execução e revisão no Gatekeeper

1. Carregar os PDFs de requisitos e actividades, seleccionar a configuração do ambiente preparado e confirmar a URL antes de iniciar.
2. Confirmar que a configuração permite mutações apenas quando o alvo é um ambiente autorizado e seguro. O `allow_mutations` do Gatekeeper não substitui a autorização nem isola os dados.
3. Acompanhar a execução e rever cada resultado, especialmente `UNVERIFIABLE`, `BLOCKED`, `PARTIAL` e `NOT_IMPLEMENTED`. Confirmar que casos CRUD não ficaram sem passos executáveis por falta de LLM/agente.
4. Comparar os resultados com a matriz e com o relatório de referência. Anotar cobertura ausente, divergências e evidências insuficientes; não converter automaticamente um resultado anterior em aprovação.
5. Confirmar limpeza dos dados de teste, quando aplicável, e guardar o relatório e a matriz final juntos, com ambiente e versão identificados.

## Limitações a verificar antes de um ensaio real

- A cobertura CRUD automática não garante eliminação; confirmar que existe um caso explícito para essa operação.
- Casos sem LLM/agente activo podem não executar os passos CRUD gerados automaticamente. Verificar os resultados e não interpretar ausência de falha como sucesso.
- Se a política impedir mutações, a execução não consegue provar criação, actualização ou eliminação efectivas.
- O guia deve ser complementado com os PDFs reais: preencher a matriz com IDs, páginas, critérios exactos e casos de teste específicos antes de iniciar os testes efectivos.
