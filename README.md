# CSD (Context and Specs Development)

CSD permite revisar qué se le pidió a un agente, qué decidió y por qué, incluso después de perder la conversación original. Los registros se guardan en cuatro archivos CSV del proyecto. Puedes consultarlos desde la terminal o en una página HTML que se abre sin conexión.

## Empezar con Homebrew en macOS o Linux

Instala CSD una vez en el equipo. Homebrew se encarga de instalar Python.

```sh
brew tap j0rgw/csd https://github.com/J0rgw/CSD.git
brew install j0rgw/csd/csd
```

Abre la terminal en la raíz del repositorio Git donde quieras usarlo y ejecuta lo siguiente.

```sh
csd init .
csd open
```

`init` crea la carpeta `.csd` y añade las instrucciones del agente a `AGENTS.md`. Al repetirlo, conserva los datos existentes y avisa si encuentra archivos incompatibles. La primera vez, el explorador se abre vacío.

## Usar la descarga en Windows, macOS o Linux

Necesitas Git y Python 3.10 o posterior. Puedes descargar el [ZIP de la versión 0.2.0](https://github.com/J0rgw/CSD/releases/download/v0.2.0/CSD-v0.2.0.zip) o hacerlo todo desde la terminal.

```sh
curl -fL -o CSD-v0.2.0.zip https://github.com/J0rgw/CSD/releases/download/v0.2.0/CSD-v0.2.0.zip
python3 -m zipfile -e CSD-v0.2.0.zip .
python3 CSD-v0.2.0/csd.py init "/ruta/al/proyecto"
cd "/ruta/al/proyecto"
python3 .csd/csd.py open
```

En PowerShell usa `curl.exe` y `py -3`. Después de la instalación, el proyecto contiene su propia copia de CSD. Para seguir los ejemplos con esa copia, sustituye `csd` por `python3 .csd/csd.py` o por `py -3 .csd/csd.py`.

## Actualizar CSD

Con Homebrew, actualiza el comando y después cada proyecto desde su raíz.

```sh
brew update && brew upgrade j0rgw/csd/csd
csd init . --update
```

Con la descarga, ejecuta `python3 CSD-v0.2.0/csd.py init "/ruta/al/proyecto" --update`. La opción `--update` sustituye `.csd/csd.py` y `.csd/PROTOCOL.md` por los de la versión que la ejecuta y no modifica los CSV. Sin ella, `init` se detiene si el proyecto tiene otra versión. Para ver la versión de un proyecto, ejecuta `python3 .csd/csd.py --version`. Revisa el cambio en Git y guárdalo con el proyecto.

## Probar la copia de desarrollo en macOS

Si quieres que el comando `csd` use tu copia de desarrollo, abre la terminal en la carpeta que contiene su archivo `csd.py` y pega estas líneas en zsh.

```sh
csd_script="$PWD/csd.py"
csd() {
  python3 "$csd_script" "$@"
}
csd help
csd help impact
```

La función sigue disponible al cambiar de carpeta y dura hasta que cierres la terminal. Para conservarla en otras sesiones, guarda la variable y la función en `~/.zshrc` con la ruta absoluta de `csd.py` en lugar de `$PWD/csd.py`. Si ya usabas Homebrew, `unfunction csd` vuelve a dejar disponible el comando instalado en la sesión actual.

## Qué registrar

Antes de hacer un cambio importante, el agente consulta el [protocolo](PROTOCOL.md). Si el cambio afecta a una restricción aprobada o tiene un impacto alto, debe esperar a que una persona lo apruebe antes de implementarlo.

| Archivo en `.csd/` | Qué se guarda |
|---|---|
| `changes.csv` | La petición original, quién la hizo y cuándo. |
| `requirements.csv` | Cada versión del requisito y sus criterios de aceptación. La versión aceptada sigue vigente hasta que se acepte otra o se retire el requisito. |
| `decisions.csv` | La decisión, sus motivos y las alternativas. La aprobación, la implementación y el resultado de las pruebas se registran por separado. |
| `relations.csv` | Los vínculos entre registros y las rutas al código y a las pruebas. Un vínculo a un requisito indica la versión exacta, por ejemplo `REQ-001@2`. |

Edita los CSV en UTF-8 y guarda juntos en Git los cambios relacionados. Conserva las versiones anteriores. Si dos ramas crean registros a la vez, revisa los identificadores antes de unirlas.

## Consultar y comprobar

Ejecuta los comandos desde la raíz del proyecto. Los ejemplos con identificadores requieren que el registro exista.

| Comando | Para qué sirve |
|---|---|
| `csd help` | Ver los comandos disponibles. Usa `csd help impact` para consultar las opciones de uno. También funcionan `csd --help` y `csd impact --help`. |
| `csd query --text "formato"` | Buscar entre los registros vigentes. Añade `--history` para incluir las propuestas y el histórico. |
| `csd show DEC-001` | Leer la decisión completa y ver sus enlaces directos. |
| `csd impact DEC-001 --depth 2` | Seguir las relaciones hasta dos pasos en ambos sentidos. |
| `csd check` | Comprobar los registros y distinguir los errores de las advertencias. |
| `csd check --against HEAD` | Comparar los registros actuales con la última revisión de Git. Esa revisión debe contener los cuatro CSV. |
| `csd render` | Actualizar `.csd/explorer.html`. Con `csd open` también se abre en el navegador. |

Las consultas indican cuántos resultados y enlaces quedan fuera. Usa `--limit` y `--offset` para ver otra página. En `impact` puedes aumentar `--depth` para seguir más relaciones. Tanto las consultas como `check` admiten `--json`.

Una prueba enlazada puede estar pendiente de ejecución. Para registrar un resultado hay que indicar qué se ejecutó, en qué revisión y con qué archivos. Si cambian esos archivos, CSD avisa de que el resultado puede haber quedado desfasado. La revisión humana sigue siendo necesaria para juzgar la decisión y comprobar quién la aprobó.

`check` devuelve 0 si todo está en orden o solo hay advertencias, 1 si encuentra errores de integridad y 2 si falla la lectura o se usa mal el comando. Al comparar con Git, solo puede detectar diferencias entre los CSV actuales y los que se guardaron en la revisión elegida.

## Pruebas y consumo de tokens

Para ejecutar las pruebas de CSD desde su repositorio, usa `python3 -B -m unittest discover -s tests -v`. Las pruebas crean sus propios repositorios temporales.

El posible ahorro de tokens está pendiente de evaluación. Para medirlo, parte de dos repositorios idénticos e instala CSD en uno. Repite las mismas tareas con el mismo modelo y las mismas herramientas en sesiones independientes. Incluye una tarea de mantenimiento sin la conversación anterior. Registra desde el cliente de IA el consumo real de cada llamada, incluidas las consultas y la escritura de registros. Compara los totales por tarea y comprueba ambos resultados con las mismas pruebas.

## Quitar CSD de un proyecto

Guarda los registros que quieras conservar. Retira los cuatro CSV, `.csd/csd.py`, `.csd/PROTOCOL.md` y el HTML generado. Borra `.csd` si queda vacía. En `AGENTS.md`, quita el bloque delimitado por `<!-- CSD:BEGIN -->` y `<!-- CSD:END -->`, incluidos los marcadores. Revisa los cambios en Git. Para quitar también el comando instalado con Homebrew, usa `brew uninstall j0rgw/csd/csd`.
