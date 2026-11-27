# CSD · Context and Specs Development v0.1

CSD conserva las peticiones, requisitos, decisiones y evidencias de un proyecto de software en su propio repositorio Git. Permite revisar qué decisión está vigente, por qué se adoptó, a qué código afecta y sobre qué archivos se verificó. La trazabilidad, la transferencia de conocimiento y el posible ahorro de tokens son hipótesis que requieren evaluación.

## Instalación y uso

### Con Homebrew (macOS o Linux)

Registra este repositorio como tap una vez por dispositivo e instala la fórmula.

```sh
brew tap j0rgw/csd https://github.com/J0rgw/CSD.git
brew install j0rgw/csd/csd
csd init "/ruta/al/proyecto"
```

### Descarga directa (Windows, macOS o Linux)

El [ZIP de v0.1.0](https://github.com/J0rgw/CSD/releases/download/v0.1.0/CSD-v0.1.0.zip) contiene el instalador y el protocolo. Puedes descargarlo desde la consola y descomprimirlo con Python.

```console
curl -fL -o CSD-v0.1.0.zip https://github.com/J0rgw/CSD/releases/download/v0.1.0/CSD-v0.1.0.zip
python -m zipfile -e CSD-v0.1.0.zip .
cd CSD-v0.1.0
```

En Windows PowerShell usa `curl.exe`. En sistemas con el intérprete disponible como `python3`, sustituye `python` por `python3`.

### Inicializar y abrir el Explorer

Se necesitan Python 3.10+ y Git en PATH. Desde esta carpeta, instala en la **raíz** del repositorio de destino. Sustituye la ruta por la de tu proyecto. En Windows también puedes usar `py -3` si selecciona Python 3.10 o posterior.

```console
python csd.py init "/ruta/al/proyecto"
cd "/ruta/al/proyecto"
python .csd/csd.py check
python .csd/csd.py open
```

La instalación crea cuatro CSV con solo la cabecera, una copia autónoma del motor, el protocolo y una sección de instrucciones en `AGENTS.md`. Puedes mover el repositorio después. Repetir la instalación conserva los registros y las instrucciones. Un archivo preexistente incompatible detiene la instalación e identifica la colisión. La actualización del motor de una versión a otra requiere revisión explícita.

## Registrar y consultar

Lee [el protocolo](PROTOCOL.md) antes de escribir. Añade filas con un editor CSV o con `csv.DictWriter` de Python, usando `encoding="utf-8"` y `newline=""`. Para las celdas de evidencia usa `json.dumps` y deja el entrecomillado CSV a la biblioteca. Guarda en Git los cuatro CSV conjuntamente cuando una transición afecte a varias filas. El Explorer es de solo lectura.

| Registro | Identidad y contenido |
|---|---|
| requirements.csv | REQ-001@1 identifica una versión inmutable con descripción, tipo, origen y criterios de aceptación. La última acción Accepted o Retired determina la vigencia. |
| decisions.csv | DEC-001 identifica una decisión, su justificación y alternativas. Estado normativo, aprobación humana, implementación y verificación se declaran por separado. |
| changes.csv | CHG-001 identifica una petición original con fecha, autor y estado. |
| relations.csv | Una terna dirigida enlaza entidades, código o pruebas. supersedes sale de la sucesora y apunta a la predecesora. |

Los siguientes ejemplos con IDs se aplican después de registrar esas entidades.

```console
python .csd/csd.py query --text "formato" --limit 5
python .csd/csd.py query --id REQ- --id DEC- --status Proposed --json
python .csd/csd.py show REQ-001
python .csd/csd.py show "REQ-001@1" --history --json
python .csd/csd.py impact DEC-001 --depth 2 --limit 10
python .csd/csd.py impact DEC-001 --depth 2 --limit 10 --offset 10 --history
python .csd/csd.py check --against HEAD --json
python .csd/csd.py render
```

- **query** devuelve resúmenes, por defecto solo vigentes. El texto se busca en todos los campos. Los varios prefijos de ID son alternativas entre sí, al igual que los varios estados. Un estado explícito amplía el ámbito a las versiones con ese estado. `--history` incluye propuestas y registros históricos.
- **show** recupera todos los campos y pagina las relaciones directas, incluyendo el enlace a la predecesora de una decisión. Un ID exacto permite inspeccionar un registro histórico o propuesto. Para requisitos sin versión selecciona la vigente. Si está retirado y se pide histórico, selecciona la última versión registrada. Una referencia exacta como `REQ-001@1` siempre indica la misma versión.
- **impact** recorre en anchura ambos sentidos de las relaciones, incluidos archivos compartidos, y conserva la dirección de cada enlace en la salida. La profundidad inicial es 2. El límite inicial de 20 se aplica a relaciones en show e impact y a registros en query. El orden es determinista para una misma instantánea.
- **Cobertura de una consulta.** `page` indica total dentro del ámbito, desplazamiento, cantidad devuelta y truncamiento. `excluded_by_scope` cuenta registros o enlaces descartados por vigencia. `omitted_relations` cuenta por tipo los enlaces conocidos sin devolver. En query son los enlaces de las coincidencias dentro del ámbito. En impact, `depth_boundary` cuenta los enlaces visibles en la frontera sin explorar. Puede haber más relaciones al otro lado. Mantén los mismos filtros al paginar, usa `--history` para ampliar el ámbito y aumenta `--depth` para explorar la frontera.
- **check** comprueba la estructura actual. `--against REF` contrasta también con un commit que contenga los cuatro CSV. Código de salida 0 para un registro sin errores (puede tener advertencias), 1 para errores de integridad y 2 para problemas de invocación o lectura.
- **render** genera `.csd/explorer.html` con los datos y controles actuales, incluyendo las incidencias detectadas. **open** lo regenera y solicita su apertura al navegador predeterminado. El HTML funciona desde disco y la búsqueda se aplica a la sección seleccionada.

## Evidencias y límites

Una referencia a una prueba permite encontrarla. Para declarar Passed o Failed, el registro incluye la comprobación, resultado, fecha, fuente, commit, estado del árbol y huellas SHA-256 de los archivos evaluados. El validador compara las huellas con los bytes actuales aunque el commit siga siendo el mismo. Un archivo histórico borrado o una huella que ya no coincide se señala como advertencia. Una ruta vigente ausente es un error.

La comparación entre instantáneas detecta eliminaciones, colisiones visibles, cambios de identidad y modificaciones retroactivas protegidas. Puede detectar la reutilización de un ID cuando deja una diferencia observable. La edición de CSV requiere coordinar escritores, especialmente al asignar IDs en dos ramas. Compara el resultado de la fusión con ambas puntas. Git conserva las pruebas documentales que se hayan versionado. La herramienta no autentica personas, ejecuta las pruebas del proyecto ni reconstruye ediciones que nunca se guardaron en Git.

El motor lee los CSV en memoria. Los límites controlan la información devuelta al agente. La frescura de evidencia se refiere a los archivos declarados y no modela el entorno de ejecución ni las dependencias omitidas. Los resultados estructurales no prueban la corrección de una decisión.

## Pruebas de la herramienta

Desde este repositorio:

```console
python -B -m unittest discover -s tests -v
```

Las pruebas instalan la herramienta en repositorios temporales y utilizan exclusivamente datos de `tests/fixtures/` o creados durante la ejecución.

## Experimento posterior

1. Parte del mismo commit en dos repositorios y conserva el mismo enunciado, modelo, herramientas, configuración y presupuesto. Instala CSD en uno. Define antes las tareas, criterios de aceptación, número de repeticiones y límites de contexto.
2. Ejecuta las mismas tareas en sesiones independientes. Alterna el orden entre repeticiones. Incluye una tarea de mantenimiento con una sesión nueva y sin conversación previa. Evalúa ambos resultados con las mismas pruebas y preguntas de trazabilidad.
3. Instrumenta el cliente de IA desde fuera de CSD. Guarda por llamada el identificador de ejecución, modelo, fase y contadores reales de entrada, salida y caché según el proveedor. Incluye instalación asistida, escritura de registros, recuperación y corrección de errores. Evita sumar dos veces tokens de caché incluidos en la entrada.
4. Compara por tarea y acumulado los consumos observados, la dispersión entre repeticiones y el cumplimiento de criterios. Declara llamadas fallidas, datos ausentes y diferencias de condiciones. Si el proveedor no expone una métrica, márcala como no disponible.

## Desinstalación

Conserva por separado los CSV y evidencias que quieras archivar. En la raíz del proyecto elimina los cuatro CSV, `.csd/csd.py`, `.csd/PROTOCOL.md` y el HTML generado si existe. Elimina la carpeta `.csd` solo si queda vacía. En `AGENTS.md` retira únicamente el bloque comprendido entre `<!-- CSD:BEGIN -->` y `<!-- CSD:END -->`, incluidos los marcadores. Si ese era su único contenido, puedes eliminar el archivo. Revisa el diff de Git para confirmar qué se retiró.
