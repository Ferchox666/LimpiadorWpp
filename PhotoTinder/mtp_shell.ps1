$ErrorActionPreference = 'Stop'
[Console]::InputEncoding = [Text.Encoding]::UTF8
[Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
try {
    $request = [Console]::In.ReadToEnd() | ConvertFrom-Json
    $shell = New-Object -ComObject Shell.Application
    function Find-Item($id) {
        $item = $shell.Namespace($id)
        if ($null -ne $item) { return $item.Self }
        # Bind files via their parent parsing name.
        $split = $id.LastIndexOf('\')
        if ($split -lt 0) { throw 'Identificador MTP inválido' }
        $parent = $shell.Namespace($id.Substring(0, $split))
        if ($null -eq $parent) { throw 'Celular desconectado, bloqueado o sin permisos de transferencia' }
        $found = $parent.ParseName($id.Substring($split + 1))
        if ($null -eq $found) { throw 'El archivo ya no está disponible en el celular' }
        return $found
    }
    function Modified($item) {
        $value = $item.ExtendedProperty('System.DateModified')
        if ($value -is [DateTime]) { return $value.ToUniversalTime().ToString('o') }
        return [string]$value
    }
    function FileName($item) {
        # FolderItem.Name may be a display name with its extension hidden.
        $name = [string]$item.ExtendedProperty('System.FileName')
        if (-not $name) { $name = [string]$item.Name }
        return $name
    }
    function Check-Item($item) {
        if ($item.IsFolder -or [long]$item.ExtendedProperty('System.Size') -ne [long]$request.size -or
            (Modified $item) -ne [string]$request.modified) {
            throw 'El archivo cambió desde el análisis; no se toca'
        }
    }
    switch ($request.operation) {
        'browse' {
            if ($request.id) { $folder = $shell.Namespace([string]$request.id) }
            else { $folder = $shell.Namespace(17) }
            if ($null -eq $folder) { throw 'Celular no disponible. Desbloquéalo y activa Transferencia de archivos (MTP).' }
            # SHCONTF_FOLDERS / NONFOLDERS + INCLUDEHIDDEN. Ask the Shell for
            # folders separately: no file size/date queries before Sent appears.
            foreach ($directories in @($true, $false)) {
                if (-not $request.id -and -not $directories) { continue }
                $items = $folder.Items()
                $flags = if ($directories) { 0x20 -bor 0x80 } else { 0x40 -bor 0x80 }
                $items.Filter($flags, '*')
                foreach ($item in $items) {
                    if ([bool]$item.IsFolder -ne $directories) { continue }
                    if (-not $request.id -and $item.IsFileSystem) { continue }
                    $record = @{
                        id = [string]$item.Path
                        name = if ($directories) { [string]$item.Name } else { FileName $item }
                        folder = $directories
                        size = if ($directories) { 0 } else { [long]$item.ExtendedProperty('System.Size') }
                        modified = ''
                    }
                    [Console]::Out.WriteLine((ConvertTo-Json -InputObject $record -Depth 4 -Compress))
                    [Console]::Out.Flush()
                }
            }
        }
        'page' {
            $folder = $shell.Namespace([string]$request.id)
            if ($null -eq $folder) { throw "Celular no disponible: $($request.id)" }
            $seen = [Collections.Generic.HashSet[string]]::new([StringComparer]::Ordinal)
            foreach ($id in $request.seen) { [void]$seen.Add([string]$id) }
            $result = [Collections.Generic.List[object]]::new()
            $count = 0
            $done = $true
            foreach ($item in $folder.Items()) {
                $id = [string]$item.Path
                if ($seen.Contains($id)) { continue }
                $name = if ($item.IsFolder) { [string]$item.Name } else { FileName $item }
                $image = (-not $item.IsFolder -and
                          $request.extensions -contains [IO.Path]::GetExtension($name).ToLowerInvariant())
                $size = if ($image) { [long]$item.ExtendedProperty('System.Size') } else { 0 }
                $modified = if ($image) { Modified $item } else { '' }
                $result.Add(@{ id=$id; name=$name; folder=[bool]$item.IsFolder; size=$size; modified=$modified })
                [void]$seen.Add($id)
                if ($image -and $size -ge $request.min_bytes -and
                    ($null -eq $request.max_bytes -or $size -le $request.max_bytes)) {
                    $count++
                    if ($count -ge $request.limit) { $done = $false; break }
                }
            }
            ConvertTo-Json -InputObject @{ entries=@($result.ToArray()); seen=@($seen); done=$done } -Depth 6 -Compress
        }
        'list' {
            if ($request.id) { $folder = $shell.Namespace([string]$request.id) }
            else { $folder = $shell.Namespace(17) }
            if ($null -eq $folder) { throw 'Celular no disponible. Desbloquéalo y activa Transferencia de archivos (MTP).' }
            $result = @(
                foreach ($item in $folder.Items()) {
                    if (-not $request.id -and (-not $item.IsFolder -or $item.IsFileSystem)) { continue }
                    @{
                        id = [string]$item.Path
                        name = if ($item.IsFolder) { [string]$item.Name } else { FileName $item }
                        folder = [bool]$item.IsFolder
                        size = if ($item.IsFolder) { 0 } else { [long]$item.ExtendedProperty('System.Size') }
                        modified = Modified $item
                    }
                }
            )
            ConvertTo-Json -InputObject $result -Depth 4 -Compress
        }
        'copy' {
            $item = Find-Item ([string]$request.id)
            Check-Item $item
            $target = $shell.Namespace([string]$request.destination)
            # CopyHere is asynchronous. Wait for exact length and successful decode
            # is performed separately by Python. The outer process enforces timeout.
            $target.CopyHere($item, 1556)
            $path = Join-Path $request.destination (FileName $item)
            do {
                Start-Sleep -Milliseconds 200
                $file = Get-Item -LiteralPath $path -ErrorAction SilentlyContinue
            } until ($file -and $file.Length -eq [long]$request.size)
            Check-Item (Find-Item ([string]$request.id))
            'true'
        }
        'delete' {
            $item = Find-Item ([string]$request.id)
            Check-Item $item
            $parent = $item.Parent
            # IFileOperation with no recycle flag: MTP has no standard recycle bin.
            # Preserve every vtable slot, even methods not used here.
            Add-Type -TypeDefinition @'
using System;
using System.Runtime.InteropServices;
public static class MtpDelete {
 [ComImport, Guid("43826D1E-E718-42EE-BC55-A1E261C37BFE"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
 interface IShellItem {}
 [ComImport, Guid("947AAB5F-0A5C-4C13-B4D6-4BF7836FC9F8"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
 interface IFileOperation {
  void Advise(IntPtr sink, out uint cookie); void Unadvise(uint cookie);
  void SetOperationFlags(uint flags); void SetProgressMessage([MarshalAs(UnmanagedType.LPWStr)] string msg);
  void SetProgressDialog(IntPtr dialog); void SetProperties(IntPtr props); void SetOwnerWindow(IntPtr hwnd);
  void ApplyPropertiesToItem(IShellItem item); void ApplyPropertiesToItems(IntPtr items);
  void RenameItem(IShellItem item, [MarshalAs(UnmanagedType.LPWStr)] string name, IntPtr sink);
  void RenameItems(IntPtr items, [MarshalAs(UnmanagedType.LPWStr)] string name);
  void MoveItem(IShellItem item, IShellItem dest, [MarshalAs(UnmanagedType.LPWStr)] string name, IntPtr sink);
  void MoveItems(IntPtr items, IShellItem dest);
  void CopyItem(IShellItem item, IShellItem dest, [MarshalAs(UnmanagedType.LPWStr)] string name, IntPtr sink);
  void CopyItems(IntPtr items, IShellItem dest);
  void DeleteItem(IShellItem item, IntPtr sink); void DeleteItems(IntPtr items);
  void NewItem(IShellItem dest, uint attrs, [MarshalAs(UnmanagedType.LPWStr)] string name,
               [MarshalAs(UnmanagedType.LPWStr)] string template, IntPtr sink);
  void PerformOperations(); void GetAnyOperationsAborted([MarshalAs(UnmanagedType.Bool)] out bool aborted);
 }
 [DllImport("shell32.dll", CharSet=CharSet.Unicode, PreserveSig=false)]
 static extern void SHCreateItemFromParsingName(string path, IntPtr bind, ref Guid iid,
                                               [MarshalAs(UnmanagedType.Interface)] out IShellItem item);
 public static void Delete(string path) {
  Guid iid = typeof(IShellItem).GUID;
  IShellItem item; SHCreateItemFromParsingName(path, IntPtr.Zero, ref iid, out item);
  var op = (IFileOperation)Activator.CreateInstance(Type.GetTypeFromCLSID(new Guid("3AD05575-8857-4850-9277-11B85BDB8E09")));
  try {
   op.SetOperationFlags(0x00000414); // SILENT | NOCONFIRMATION | NOERRORUI, NOT ALLOWUNDO
   op.DeleteItem(item, IntPtr.Zero); op.PerformOperations();
   bool aborted; op.GetAnyOperationsAborted(out aborted);
   if (aborted) throw new Exception("Borrado cancelado o bloqueado por el teléfono");
  } finally { Marshal.ReleaseComObject(op); Marshal.ReleaseComObject(item); }
 }
}
'@
            [MtpDelete]::Delete([string]$request.id)
            foreach ($remaining in $parent.Items()) {
                if ($remaining.Path -eq $request.id) { throw 'El teléfono no confirmó el borrado; archivo aún presente' }
            }
            'true'
        }
        default { throw 'Operación MTP desconocida' }
    }
} catch {
    [Console]::Error.WriteLine(($_ | Format-List * -Force | Out-String))
    [Console]::Error.WriteLine($_.Exception.ToString())
    exit 1
}
