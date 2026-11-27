# Protocolo CSD v0.1

Los cuatro CSV de `.csd/` son el registro del proyecto. El HTML es una instantánea derivada. Versiona en Git los CSV junto con el cambio que documentan.

## Secuencia de trabajo

1. Conserva la petición de cambio relevante en `changes.csv`, con autor y fecha. Identifica requisitos afectados.
2. Recupera contexto con `query`, `show` e `impact`. Lee los contadores de omisiones. Amplía límite, desplazamiento, profundidad o histórico hasta revisar restricciones, dependencias y contradicciones pertinentes.
3. Antes de implementar, registra decisiones significativas, su origen real, justificación declarada y alternativas relevantes. Vincula la petición y las versiones exactas de requisitos. Omite detalles triviales. Documenta resultados observables, sin cadenas privadas de razonamiento.
4. Si la decisión tiene alto impacto o modifica una restricción aprobada, usa `Proposed,Pending` y solicita aprobación humana explícita. **Solo implementa una decisión Accepted con aprobación Approved o NotRequired**. Usa NotRequired exclusivamente cuando no se requiera aprobación. Conserva autor humano, fecha y referencia consultable de la aprobación. El agente no puede concederla ni deducirla del silencio.
5. Implementa, enlaza archivos de código y pruebas y actualiza el estado de implementación. Registra cada resultado de verificación que declares con su evidencia. No inventes aprobaciones, ejecuciones, fuentes o motivos desconocidos.
6. Ejecuta `check` y, si existe una base versionada, `check --against REF`. Investiga errores y advertencias. Regenera con `render`.

## Formato estable

CSV UTF-8 (lectura también con BOM), coma, primera fila obligatoria, comillas dobles según el módulo csv de Python. Fechas de registros AAAA-MM-DD. Campos obligatorios salvo alternativas y evidencias condicionales. El orden exacto de columnas es:

```text
requirements.csv
id,version,title,description,type,origin,status,acceptance_criteria
decisions.csv
id,title,decision,rationale,alternatives,origin,author,status,approval_status,approval_evidence,implementation_status,verification_status,verification_evidence,date
changes.csv
id,original_request,date,author,status
relations.csv
source,relation,target
```

- IDs por entidad: REQ-001, DEC-001, CHG-001. Siguiente entero positivo tras el máximo histórico, mínimo tres dígitos, sin límite de tres cifras. Nunca renumeres, recicles o elimines un ID publicado. Las versiones son enteros positivos consecutivos desde 1. Las ramas Git pueden asignar el mismo ID. Coordina las altas o reconcilia antes de integrar, revisando ambas bases y todas las referencias. Un ID repetido no representa una fusión automática.
- Requisitos: tipo Functional, Quality o Constraint. Origen Human o Agent. Estado Proposed, Accepted, Rejected o Retired.
- Decisiones: origen Human o Agent según quién introdujo la decisión, independientemente del autor del registro. Estados Proposed, Accepted, Rejected, Superseded o Retired. Aprobación NotRequired, Pending, Approved o Declined. Implementación Pending, Partial o Implemented. Verificación Unverified, Passed o Failed.
- Cambios: Open pasa a Closed o Withdrawn. Ambos estados son terminales. Conserva el texto original. Un cambio cerrado puede tener relaciones históricas relevantes.
- Requisito vigente: recorre versiones en orden numérico. Proposed y Rejected no cambian la vigencia. Accepted sustituye la última versión normativa. Una **nueva fila Retired** retira la versión aceptada vigente y conserva su contenido histórico. Puede reactivarse con otra versión Accepted. No conviertas una antigua Accepted en Retired. Una propuesta solo puede pasar a Accepted o Rejected antes de que una versión normativa posterior haya entrado en vigor. Nunca cambies retroactivamente el contenido de una versión.
- Decisiones: Proposed pasa a Accepted o Rejected. Para sustituir una Accepted, crea una nueva decisión y enlaza sucesora → supersedes → predecesora. Mientras la sucesora sea Proposed, la anterior continúa Accepted. En la misma edición que acepta la sucesora, marca la anterior Superseded. Debe existir una sola sucesora efectiva directa. Una sucesora más tarde retirada o sustituida conserva esa sucesión. Retired registra una retirada sin reemplazo. Rejected, Superseded y Retired son terminales. Conserva contenido, justificación, alternativas y enlaces de las decisiones que llegaron a Accepted. El título, origen, autor y fecha identifican la decisión desde su alta.
- Proposed y Rejected requieren implementación Pending y verificación Unverified. Rejected admite Declined o NotRequired. Una aprobación denegada requiere Rejected. Accepted, Superseded y Retired requieren aprobación Approved o NotRequired. Aprobación y verificación son independientes del estado normativo. Una ejecución Passed o Failed requiere al menos implementación Partial. Los estados de implementación y verificación de decisiones históricas describen lo observado entonces.

## Relaciones

Una propuesta de requisito anterior a una acción normativa posterior se consulta como histórica. En decisiones, una marca Superseded prematura deja vigente a la predecesora autorizada hasta que exista una sucesora efectiva y genera un error de integridad. Una decisión marcada Accepted sin la aprobación requerida aparece con vigencia indeterminada.

| Relación | Origen | Destino |
|---|---|---|
| satisfies | decisión | versión de requisito |
| depends_on, conflicts_with | decisión o versión de requisito | decisión o versión de requisito |
| supersedes | decisión | decisión predecesora |
| implemented_by | decisión o versión de requisito | archivo de código |
| verified_by | decisión o versión de requisito | archivo de prueba |
| originates_from | decisión o versión de requisito | cambio |

Referencia exacta de requisito: REQ-001@2. Las rutas son relativas a la raíz Git, usan / y permanecen dentro del repositorio. Conserva los enlaces históricos aunque desaparezcan sus archivos. Un archivo ausente en una propuesta pendiente o entidad vigente es un error. En una entidad histórica es un aviso. verified_by identifica una prueba, incluso si nadie la ha ejecutado.

## Evidencia

La celda approval_evidence de Approved o Declined contiene un objeto JSON con tres cadenas obligatorias. `human` identifica a la persona que concedió o denegó la aprobación, `date` guarda la fecha AAAA-MM-DD y `reference` remite a su declaración explícita. El agente transcribe esa declaración. La herramienta comprueba la estructura, y la revisión humana comprueba la atribución.

La celda verification_evidence de Passed o Failed contiene un objeto JSON con estos campos.

| Campo | Contenido |
|---|---|
| git | OID completo del commit base (HEAD durante la comprobación). |
| dirty | Booleano. Indica si había modificaciones locales o archivos sin seguimiento al evaluar. |
| files | Objeto ruta → SHA-256 de los bytes evaluados. Incluye **todos** los archivos enlazados por implemented_by y verified_by y las demás entradas locales que hayan afectado la ejecución, incluso sin confirmar. Debe haber al menos una entrada. |
| command, date, result | Comprobación realizada, fecha AAAA-MM-DD y resultado Passed o Failed coincidente con la columna. |
| reference | Referencia o descripción consultable del resultado observado (p. ej., registro de ejecución). |

Captura el commit, el estado del árbol y las huellas **durante la ejecución**, antes de posteriores ediciones. Sin commit de base, deja Unverified hasta disponer de evidencia identificable. Usa `git rev-parse HEAD`, `git status --porcelain --untracked-files=normal` y `hashlib.sha256` sobre los bytes. Si faltan evidencias, deja los campos vacíos y conserva Unverified o Pending según corresponda. Al sustituir una evidencia, conserva la anterior en Git.

El control compara las huellas con los archivos actuales, comprueba que el commit está disponible y señala cambios en las rutas relacionadas. Una evidencia coincidente describe esos artefactos. No acredita el entorno, dependencias omitidas o el comportamiento de todo el árbol actual.

## Alcance de la auditoría

`check --against REF` contrasta con la instantánea de los cuatro CSV en el commit indicado. Protege filas, relaciones, identidad, versiones, contenido aceptado y transiciones normativas. Para comparar commits distantes admite transiciones legítimas indirectas de propuestas. Un cambio ya fusionado con identidad y contenido indistinguibles, la actividad entre dos instantáneas o una aprobación fabricada requieren revisión humana. Antes de fusionar ramas que asignaron IDs, compara con las dos puntas. Los controles estructurales no miden la corrección semántica, la cobertura del conocimiento ni la calidad del software.
