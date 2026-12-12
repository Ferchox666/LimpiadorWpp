# PhotoTinder

Aplicación de escritorio en Python + Tkinter para carpetas locales y celulares
USB/MTP en Windows y Android por ADB. No usa servidor, navegador, cuentas ni servicios externos.
Las imágenes no se suben a Internet.

## Interfaz

Tema oscuro unificado en todas las pantallas y en el selector local/MTP/ADB:
botones, campos y tarjetas con esquinas redondeadas, tipografía Segoe UI,
colores de acción consistentes y estados de foco, pulsación y deshabilitado.
Se mantiene Tkinter/ttk y Pillow, sin dependencias nuevas. Las ventanas y
listas desplegables del sistema conservan las limitaciones visuales de Tk.
Los filtros tienen desplazamiento vertical y navegación fija; el selector
mantiene su confirmación arriba y la lista con scroll.

## Abrir en Visual Studio Code (Windows)

1. Abre esta carpeta `PhotoTinder` con **Archivo → Abrir carpeta**.
2. Ejecuta `.\Iniciar.bat` desde la terminal integrada, o haz doble clic en él.
   El primer arranque crea `.venv` e instala Pillow si aún no existe
   el entorno; necesita Python 3.10+ (recomendado 3.12) e Internet para instalar.
   Los siguientes arranques funcionan sin conexión.
3. Opcional: instala la extensión Python de Microsoft, selecciona el intérprete
   `.venv\Scripts\python.exe` y ejecuta `app.py`.

Instalación manual / reparación del entorno, desde esta carpeta:

```powershell
py -3 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe app.py
```

No hace falta activar el entorno ni cambiar la política de PowerShell.
Puedes mover la carpeta de código a `~/PhotoTinder`; recrea `.venv` en el destino
con los comandos anteriores (los entornos virtuales no son portables).

En Linux/macOS: `python3 -m venv .venv`, `.venv/bin/python -m pip install -r requirements.txt`,
`.venv/bin/python app.py`. Tkinter debe estar instalado; en Debian/Ubuntu:
`sudo apt install python3-tk python3-venv`.

## Flujo

1. Elige cualquier carpeta con el selector local o escribe su ruta.
   Un clic resalta una carpeta: **Elegir carpeta seleccionada** la confirma
   sin abrirla ni listar su contenido. **Elegir carpeta abierta** confirma
   la ubicación actual, independientemente de la fila resaltada.
   Por defecto se analiza **solo la carpeta elegida**. Activa explícitamente
   **Incluir subcarpetas** para recorrerlas; el ámbito se confirma en filtros y
   durante el análisis. Los enlaces simbólicos se omiten.
2. Pulsa **Siguiente**. Todos los filtros son opcionales; campos vacíos significan
   sin límite. Peso usa KB/MB binarios (1024). Resolución permite límites de ancho
   y alto independientes, en píxeles. Los límites son inclusivos.
   El desplegable de relación incluye **Cualquiera, 1:1, 4:3, 3:4, 16:9, 9:16,
   3:2, 2:3 y 21:9**. También puedes escribir una relación personalizada (`5:4`)
   o un decimal (`1,5`). «Cualquiera» o vacío desactivan ese filtro.
   Tolerancia relativa 3% significa
   ±3% de la relación elegida. La orientación considera EXIF.
3. Configura **Imágenes por lote** (por defecto **500**, entero mayor que cero)
   y pulsa **Analizar y comenzar →**. La enumeración se detiene al reunir las
   candidatas del lote: **ADB termina el comando justo después de la candidata
   500**, sin consultar los metadatos de miles de imágenes restantes. Se congelan
   las rutas/metadatos de ese lote y solo se descargan/validan sus imágenes.
   Se muestra **Lote 1 · Imágenes 1 a 500 · Total por determinar**. El total
   real se confirma al llegar al final; no se demora el primer lote para contarlo.
   Cada lote puede contener imágenes que no superen los filtros o estén corruptas.
   El filtro de peso se aplica al enumerar, sin descargar originales.
   **Empezar desde el N.º** vale **1** por defecto. Por ejemplo, **300** omite
   las primeras **299 candidatas**, sin descargarlas ni analizarlas, y forma el
   primer lote con las posiciones **300 a 799**; el siguiente empieza en **800**,
   también mediante precarga. Si hay menos imágenes, se muestra el rango real.
   Se cuentan imágenes de formato y peso admitidos, **antes** de evaluar relación,
   dimensiones y legibilidad; no se cuentan archivos ajenos ni carpetas.
   No se excluyen imágenes por su nombre o prefijo, incluidas `.trashed-…`.
   El ámbito incluye subcarpetas solo si lo activaste.
   El orden es el de enumeración del transporte, no el de la galería: local por
   nombre, ADB por grupo/nombre y MTP según el proveedor de Windows; se recorre
   primero la carpeta actual y luego las subcarpetas pendientes.
   **Los números de una sesión nueva pueden cambiar** si se retiraron, añadieron
   o renombraron archivos, si cambias filtros/ámbito/modo, o si MTP cambia su orden.
   No se ajustan automáticamente por los traslados de sesiones anteriores.
   Para retomar exactamente usa **Guardar progreso / Reanudar progreso guardado**:
   se conservan el cursor estable y el inicio elegido, sin volver a saltar las
   primeras imágenes. Las omitidas no cuentan como conservadas ni revisadas.
   No bloquea la ventana y se puede cancelar. Archivos corruptos,
   inaccesibles y dimensiones potencialmente peligrosas se omiten y registran.
   Sin filtros se incluyen todas las imágenes legibles de los formatos admitidos.
4. Revisa con **← conservar** y **→ marcar para cuarentena**, o los botones.
   El contador indica la imagen actual y cuántas quedan en el lote, no el número
   de traslados. Solo se revisan las coincidencias legibles de ese lote.
   GIF/TIFF animados o multipágina se muestran por su primer fotograma/página.
   El visor central usa **contain/fit**: muestra toda la imagen, sin recortes ni
   distorsión, respeta EXIF y también amplía las imágenes pequeñas. Se reajusta
   al tamaño real del contenedor al redimensionar la ventana. Las cinco tarjetas
   de rescate están en una **columna lateral derecha**, no debajo de la foto.
5. Las últimas **cinco marcadas para eliminar** permanecen en emergencia,
   con miniaturas y botón **Rescatar**. Las conservadas no desplazan esta ventana.
   Al marcar una sexta, la más antigua se mueve a la **carpeta numerada de la
   sesión en el Escritorio** (`Papelera_PhotoTinder_001`, `_002`, `_003`…).
6. Al terminar aparece «Revisión terminada». Pulsa **Concluir**: **Sí** envía las
   pendientes a esa carpeta, **No** las salva, **Cancelar** permite seguir.
   También puedes concluir anticipadamente; las no revisadas quedan intactas.
   El resumen informa lo enviado, conservado, rescatado, no revisado y los errores.
7. Desde el resumen pulsa **Analizar siguiente lote →**. Se continúa desde un
   **cursor estable**, nunca desde un índice de fila: ADB usa grupo/nombre en
   orden binario, local usa nombre y MTP conserva identificadores ya visitados.
   Retirar fotos de lotes anteriores no desplaza ni salta las siguientes.
   Si un lote termina exactamente en el límite, puede ser necesaria una última
   consulta para confirmar que no queda ninguna candidata. Si un lote no tiene
   coincidencias, también puedes avanzar. Los contadores y la cuarentena son
   comunes a todos los lotes de la sesión.
   Mientras revisas se enumera y analiza **solo el siguiente lote** en un worker,
   con una caché independiente y sin cambiar de pantalla. El indicador muestra
   «Preparando lote … en segundo plano», «Siguiente lote: listo» (con el número
   de coincidencias) o «Sin más imágenes». Si ya está listo se reutiliza, sin
   volver a listar ni descargar. Los traslados a cuarentena tienen prioridad:
   esperan como máximo la lectura/transferencia activa antes de tomar el
   dispositivo; no se ejecutan comandos de precarga en paralelo con ellos.
   Cancelar la carga, cambiar de carpeta o salir cancela la precarga y limpia
   su caché. Su cursor solo se confirma al adoptar el lote: cancelar o guardar
   progreso antes de adoptarlo no salta esas imágenes.
8. **Pausar** mantiene las decisiones y las cinco pendientes en memoria.
   Para cerrar y continuar otro día, pulsa **Concluir** (también sirve a mitad
   del lote), resuelve las pendientes y elige **Guardar progreso para salir…**
   en el resumen. Guarda el JSON y luego usa **Reanudar progreso guardado…**
   en la pantalla inicial. Conserva rutas, filtros, lote, decisiones completadas,
   contadores, cursor de enumeración y destino de cuarentena; solo vuelve a cargar las imágenes aún
   no revisadas. En USB, reconecta el mismo teléfono con los permisos originales.
   El JSON contiene rutas/nombres privados: no lo compartas sin revisarlo.
   No hay autoguardado: conserva el último JSON antes de cerrar.

## Seguridad y límites

- **Todos los modos (local, MTP y ADB) mueven a una carpeta numerada en el Escritorio.**
  Se usa el Escritorio real del usuario de Windows, incluso si está redirigido
  a OneDrive; si no está configurado, se usa `~/Desktop`. Se crea automáticamente
  el destino al realizar el primer traslado de cada revisión. Si no descartas
  nada o conservas todas las pendientes, no se crea una carpeta vacía.
  Se toma el mayor número existente y se reserva el siguiente mediante creación
  exclusiva: no se reutilizan huecos ni se mezclan sesiones, incluso si hay dos
  instancias abiertas. Después de `_999` se continúa con `_1000`.
  La sexta marca y **Concluir** de una misma revisión usan siempre la misma carpeta;
  **Elegir otra carpeta** inicia una revisión nueva. La ruta concreta aparece en la
  revisión, la confirmación y el resumen. Las carpetas anteriores, incluida la
  antigua `Papelera_PhotoTinder` sin número, no se modifican.
  Dentro de cada carpeta, los nombres repetidos reciben sufijos `_1`, `_2`, etc.,
  sin sobrescribir.
- Primero se copia el original, se fuerza la escritura a disco y se comprueba
  el tamaño y SHA-256 de la copia guardada frente al archivo transferido. En MTP/ADB
  se descarga de nuevo el original, se valida su tamaño y decodificación completa;
  **nunca se mueve la miniatura de caché**. Solo después se retira el origen.
  Un fallo de transferencia, cancelación o falta de espacio no elimina el original.
  Si falla el retiro del origen, se conserva la copia verificada y se informa su ruta;
  puede quedar el archivo en ambos lugares. No hay reintentos automáticos.
- Antes de mover cada archivo se comprueba que tamaño y fecha de modificación
  coincidan con el análisis. Evita editar/mover archivos mientras los revisas.
  La instantánea corresponde al lote cargado, no a toda la carpeta. No es una
  vigilancia en tiempo real: archivos nuevos o renombrados antes del cursor
  pueden no aparecer; para volver a detectarlos, inicia una sesión nueva.
  Local/ADB pueden leer/ordenar nombres del directorio para posicionar el cursor,
  pero no validan ni consultan metadatos de imágenes posteriores al límite del lote.
- Cerrar sin concluir conserva las pendientes. Un cierre forzado también las deja
  intactas, aunque un traslado ya iniciado podría completarse.
- Lo ya movido no se rescata desde la app: abre `Papelera_PhotoTinder_NNN` en el
  Escritorio y mueve manualmente las imágenes que quieras recuperar.
  El guardado de progreso es explícito desde el resumen; sin guardar,
  al reiniciar se vuelve a analizar. Los traslados ya confirmados permanecen.
- Los errores no se cuentan como traslados exitosos. El registro de errores
  se muestra al concluir y puede copiarse desde el cuadro de texto.
- El análisis carga una imagen a la vez; vistas y traslados trabajan fuera del
  hilo de interfaz. Imágenes muy grandes pueden consumir memoria; Pillow bloquea
  dimensiones sospechosas. No se incluyen formatos RAW/HEIC sin soporte adicional.

## Pruebas

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
```

Las pruebas usan imágenes y cuarentenas temporales y transportes MTP/ADB simulados:
no tocan tus fotos ni ejecutan borrados reales en el celular.

## Celular por USB / MTP (Windows)

1. Conecta el teléfono, **desbloquéalo**, selecciona **Transferencia de archivos /
   Android Auto (MTP)** en las opciones USB y acepta el permiso. Comprueba que
   puedes abrirlo en **Este equipo**. Usa un cable de datos, no solo de carga.
2. En PhotoTinder pulsa **Celular / MTP…**. Abre el dispositivo y después el
   almacenamiento interno o tarjeta SD con doble clic o **Abrir**. Navega hasta,
   por ejemplo, `Android/media/com.whatsapp/WhatsApp/Media/WhatsApp Images`
   (en otros teléfonos puede estar en `WhatsApp/Media/WhatsApp Images`).
   Pulsa **Elegir carpeta seleccionada** para no entrar en una carpeta pesada,
   o **Elegir carpeta abierta** para confirmar la ubicación actual. **Subir** vuelve al nivel anterior;
   **Actualizar** permite repetir la detección después de desbloquear/conectar.
   El selector muestra la ruta actual, carpetas primero y archivos con tipo y tamaño,
   con desplazamiento vertical. Usa doble clic o Enter para abrir una carpeta.
   **Elegir carpeta abierta** se habilita desde el almacenamiento interno/SD,
   no en la lista de dispositivos ni en el teléfono sin abrir su almacenamiento.
   **Elegir carpeta seleccionada** permite seleccionar el almacenamiento desde
   la lista del teléfono, pero no elegir el dispositivo como si fuera una carpeta.
   Las lecturas tienen una barra de actividad y **Cancelar carga**. En ADB y MTP
   se solicitan **primero las subcarpetas**, sin leer tamaños/fechas de miles de
   archivos antes de mostrar `Sent`; después llegan los archivos en tandas de
   hasta 100 entradas. Puedes seleccionar una carpeta con un clic, elegirla sin
   abrirla o entrar con doble clic/Enter **mientras continúa la carga**.
   Abrir otra carpeta, subir de nivel o confirmar una selección cancela la lectura
   anterior; sus resultados tardíos se descartan. **Cancelar carga** conserva las
   carpetas ya visibles y marca el listado como parcial. Si falla una lectura,
   se conserva lo recibido (o el listado anterior si aún no había datos), con el
   error visible. **Actualizar** reinicia la lectura. MTP puede tardar al consultar
   inicialmente al proveedor de Windows; esa llamada también se puede cancelar.
   En los tres modos, el botón de confirmación está en una barra superior fija;
   solo el listado se expande y tiene scroll vertical y horizontal. El tamaño
   mínimo del selector es 650 × 440.
3. Aplica los mismos filtros y decide si incluir subcarpetas. Antes del análisis
   se muestra un aviso de traslado a cuarentena que debes aceptar.
4. Primero se enumeran nombres y tamaños; el filtro de peso evita transferencias
   innecesarias. Se descarga y valida una imagen a la vez, respetando EXIF,
   para aplicar orientación, dimensiones y relación (incluidos cuadrados/QR).
   Se informa el progreso; corruptas o inaccesibles se omiten con su error.
   El contador usa las imágenes legibles coincidentes del lote actual,
   igual que en el modo local; solo el siguiente lote se prepara en segundo plano,
   nunca todos los lotes restantes.
5. **← conserva**, **→ marca para cuarentena**. Las últimas **5 marcadas**
   siguen en el panel lateral de rescate; conservar no desplaza esta ventana.
   **Al marcar una sexta se mueve la más antigua a `Papelera_PhotoTinder_NNN`
   en el Escritorio, verificando la transferencia antes de retirarla del teléfono.**
6. **Concluir → Sí** mueve las pendientes a cuarentena; **No** las conserva;
   **Cancelar** permite seguir rescatando. Salir sin concluir conserva las
   pendientes; las no revisadas nunca se eliminan. Haz una copia de seguridad.

### Funcionamiento y límites de MTP

- Requiere Windows PowerShell 5.1 y el proveedor/controlador MTP de Windows
  (Shell COM); no necesita paquetes Python adicionales. No convierte rutas
  `Este equipo/...` a rutas NTFS. El selector de carpetas habitual continúa
  funcionando exclusivamente para rutas locales.
- Cada operación Shell se ejecuta en un proceso independiente con **60 segundos
  de tiempo límite**, fuera de Tkinter. Si no hay dispositivos o permisos se
   ofrecen instrucciones para desbloquear y habilitar MTP. **Cancelar análisis**
   activa la bandera revisada entre carpetas, archivos y etapas de validación,
   e interrumpe el proceso de lectura/copia en curso. La interfaz vuelve a filtros
   conservando los valores; no se habilita ningún borrado durante el análisis.
- Se valida la imagen original y se guarda una vista previa orientada de hasta
  1600 × 1600 en una caché temporal local por sesión. El nombre, peso y resolución
   mostrados son del original, no de esa vista. Las miniaturas del panel lateral usan
  la caché, sin volver a leer USB. Los originales transferidos se descartan
  después de validarlos. La caché no es una copia de seguridad y puede dejar
  residuos temporales si se fuerza el cierre del proceso.
- El análisis inicial puede tardar bastante: para saber dimensiones fiables y
  detectar corrupción, MTP requiere copiar el original. Se procesa secuencialmente
  para no saturar el teléfono; no se promete análisis instantáneo de miles de fotos.
- Antes de copiar y eliminar se comprueban identificador, tamaño y fecha de
  modificación que exponga el dispositivo. Algunos teléfonos no proporcionan
  fecha fiable: esto **no es una comprobación criptográfica**. No edites ni muevas
  los archivos durante la sesión.
- Solo tras guardar y verificar la copia en cuarentena, el retiro del origen
  usa `IFileOperation` sin opción de papelera y comprueba que el
  archivo desaparezca. Desconexiones, cambios y bloqueos se registran en el
  resumen y **no se reintentan automáticamente**. Si el borrado agota el tiempo
  límite, su resultado puede ser incierto: compruébalo en el teléfono; no se
  contabiliza como éxito confirmado, pero la copia en el Escritorio se conserva.
  Una operación USB iniciada podría terminar
  aunque se cierre su proceso intermediario.
- Si el teléfono no aparece, usa **Actualizar** tras reconectarlo. Las carpetas
  restringidas por Android no se pueden abrir sin los permisos del dispositivo.
  iPhone/PTP y otros proveedores Shell no tienen compatibilidad garantizada.

Prueba manual recomendada con un teléfono real: crea una carpeta desechable con
8 imágenes y un JPG corrupto, comprueba filtros y contador, marca 5, rescata una,
conserva otra y marca hasta desplazar la más antigua; verifica en el teléfono
qué se movió y que el original completo esté en cuarentena. Prueba Concluir con
Sí/No y una desconexión. **No uses fotos importantes para probar traslados.**
Las pruebas automatizadas simulan MTP;
no sustituyen la validación del controlador concreto del teléfono.

## Android por ADB (alternativa recomendada si MTP falla o es lento)

1. Descarga **SDK Platform-Tools** desde
   <https://developer.android.com/tools/releases/platform-tools>, descomprímelo y
   añade esa carpeta al **PATH** de Windows. No necesitas Android Studio ni root.
   Cierra y vuelve a abrir PhotoTinder/VS Code después de cambiar PATH.
   Comprueba en una terminal nueva: `adb version`.
2. En Android habilita **Opciones de desarrollador** (habitualmente pulsando siete
   veces Número de compilación) y activa **Depuración USB**. Conecta un cable
   de datos, desbloquea el teléfono y acepta la huella RSA **solo en tu PC de confianza**.
   `adb devices -l` debe mostrar el estado `device`:
   - `unauthorized`: falta aceptar la autorización RSA en el teléfono.
   - `offline`: reconecta el cable y revisa la conexión/controlador USB.
   - Sin dispositivos: prueba otro cable/puerto y el controlador USB del fabricante.
3. Pulsa **Android / ADB…**. Se detecta `adb` automáticamente desde PATH;
   si falta se muestran instrucciones. Se listan los dispositivos por modelo
   y número de serie; cada operación se dirige al dispositivo elegido, incluso
   si hay varios conectados. Los no autorizados se indican sin ocultar los disponibles.
4. Abre tu teléfono: el punto inicial es `/sdcard` (almacenamiento compartido).
   Navega a `DCIM`, `Pictures` o
   `Android/media/com.whatsapp/WhatsApp/Media/WhatsApp Images`.
   Usa **Subir nivel**, **Actualizar**, **Elegir carpeta seleccionada** o
   **Elegir carpeta abierta**, igual que en MTP.
   No se accede a los datos privados de otras apps ni se eluden permisos de Android.
5. Los filtros, EXIF, contador **1 de N**, flechas, miniaturas y rescate son los
   mismos que en carpetas locales/MTP. ADB transfiere los originales sin Shell COM;
   suele ser más estable y rápido. El listado ADB se detiene en la candidata 500
   (o tamaño configurado) y se descargan/validan solo las imágenes del lote activo.
   El siguiente comando continúa después del último nombre, aunque se hayan
   retirado fotos anteriores; no mantiene un subproceso abierto durante la revisión.
   El progreso distingue **enumeración**, **transferencia** y **validación**:
   encontrar 309 archivos no significa haber validado 309 imágenes. Durante la
   enumeración aún no se calculan coincidencias. Se muestran carpeta/archivo
   actual, imágenes procesadas/candidatas, coincidencias y motivos de descarte.
   No se excluyen archivos ni carpetas por nombre o prefijo. Se omiten formatos no admitidos y archivos
   fuera del rango de peso, antes de transferir. Relación **1:1** solo admite
   imágenes aproximadamente cuadradas dentro de la tolerancia elegida, respetando
   EXIF. Los rechazos por relación, otros filtros y errores se cuentan por separado;
   el diagnóstico se conserva en el resumen, incluso si hay cero coincidencias.
6. **ADB mueve a `Papelera_PhotoTinder_NNN` en el Escritorio**, igual que local/MTP.
   Las primeras cinco marcadas quedan intactas: puedes rescatarlas. Se mueve la
   más antigua al marcar una sexta, o las pendientes tras **Concluir → Sí**.
   **No** conserva las pendientes, **Cancelar** continúa y cerrar sin concluir
   no toca las pendientes. El original solo se retira tras verificar la copia.
   El resumen distingue éxitos y fallos; no hay reintentos automáticos.

### Seguridad y límites de ADB

- No se ejecutan comandos mediante una shell del PC. Las rutas usadas en la shell
  Android se escapan; la navegación omite enlaces simbólicos hijos. Requiere un
  Android con shell, `stat` (toybox), `printf` y `rm` estándar.
- Se comprueban tamaño y fecha de modificación antes/después de transferir y antes
  de borrar; se confirma la ausencia tras borrar. La fecha ADB tiene precisión de
  segundos y no sustituye una comparación criptográfica. No edites ni muevas fotos
  durante la revisión. Un archivo cambiado o inaccesible se reporta como fallo.
- Lecturas y transferencias ADB tienen un límite de **300 s por comando**. **Cancelar carga**
   del selector termina el proceso de lectura y descarta respuestas tardías.
   **Cancelar análisis** vuelve inmediatamente a filtros, manteniendo los valores.
   La misma bandera llega al listado, las comprobaciones de metadatos y `adb pull`;
   se comprueba cada 50–100 ms mientras espera un subproceso, que se termina y recoge
   sin esperar al límite de 300 s. Durante el listado se cuentan los registros
   recibidos, incluso en Windows; durante las descargas se muestra el archivo,
   las imágenes procesadas y el tiempo transcurrido. No se ejecuta `adb kill-server` ni se afectan
   conexiones de otras aplicaciones. Si estaba decodificando una imagen en Pillow,
   esa llamada puede terminar en segundo plano, pero no continúa con otro archivo
   ni bloquea la interfaz. Cada ejecución tiene su propia bandera y caché: los
   resultados tardíos cancelados no interfieren al iniciar un análisis nuevo.
   La cancelación del análisis nunca mueve ni borra originales.
   Un timeout al retirar el origen tiene resultado incierto: revisa el dispositivo
   manualmente; la copia verificada en el Escritorio se conserva.
- La caché de vistas previas y los límites de formatos son los mismos que en MTP.
  No se soportan rutas con nombres incompatibles con el sistema de archivos del PC.
- ADB no requiere activar MTP; ambos modos siguen disponibles por separado.
  Desactiva Depuración USB o revoca la autorización del PC cuando ya no la necesites.

## Diagnóstico y codificación

### Listado ADB incompleto no significa «Sin coincidencias»

- Se diferencian **elementos recibidos**, archivos clasificados, candidatas y
  **imágenes validadas**. Recibir 1776 registros no significa haber evaluado
  1776 fotos contra la relación 1:1: la relación se aplica después de descargar.
- Un timeout, desconexión, salida truncada o error de `stat` conserva los registros
  completos ya recibidos. Se muestra **Listado incompleto**, con el motivo y la
  ruta exacta en el diálogo, el detalle de la pantalla y consola/log. No se
  transforma el fallo en un lote vacío ni en «Sin coincidencias».
- Puedes reintentar desde filtros o elegir explícitamente **Analizar listado
  parcial**. En ese caso se advierte que el total real de la carpeta es desconocido;
  los lotes se forman solo con los archivos recuperados. El guardado de progreso
  conserva esa advertencia. No se considera completo un listado parcial.
- Un error de metadatos de un archivo no interrumpe el listado de todos sus
  hermanos; se registra la ruta que falló. Se usa una sola consulta `stat`
  por archivo para obtener tamaño y fecha.
- Las subcarpetas encontradas se cuentan. Si **Incluir subcarpetas** está
  desactivado se indica cuántas no se recorrieron; si está activado se guardan
  en una cola persistente. Sus archivos completan los lotes siguientes sin
  perder las carpetas pendientes al llegar al límite de 500.
- Al cancelar, la interfaz vuelve inmediatamente y conserva el último progreso.
  Cuando termina de recoger el subproceso se actualiza el resumen con los
  registros completos recuperados; no se reinicia el contador a `0/0`.

- `Iniciar.bat` configura consola y Python en UTF-8. El puente MTP carga explícitamente
  su script como UTF-8, incluso en Windows PowerShell 5.1, para preservar mensajes
  como **Desbloquéalo**.
- La interfaz explica qué revisar ante bloqueo, modo USB incorrecto o fallo COM/Shell.
  El detalle técnico completo (operación, identificador, salida de error y traceback)
  se imprime en consola y se guarda en
  **`%LOCALAPPDATA%\PhotoTinder\phototinder.log`** al ejecutar `app.py`.
  El log rota a 2 MB con dos copias. Puede incluir nombres/rutas de archivos:
  revísalo antes de compartirlo. En sistemas sin LOCALAPPDATA se usa
  `~/PhotoTinder/phototinder.log`.
- Para informar un fallo, indica MTP o ADB, modelo/Android, pasos realizados y copia
  el error del log. No se ocultan fallos COM ni se vacía el listado anterior como
  si la carpeta estuviera vacía. Algunos proveedores MTP devuelven una lista vacía
  sin error cuando están bloqueados: la app lo advierte, pero no puede distinguirlo
  de una carpeta realmente vacía.
- Valida ambos modos en un teléfono real con una carpeta **desechable** de ocho
  imágenes: prueba navegación, cancelación, filtros, contador, rescate, sexta marca,
  Concluir Sí/No/Cancelar y desconexión. Las pruebas automáticas no ejecutan ADB ni
  borran fotos reales y no sustituyen esta comprobación del dispositivo/controlador.
