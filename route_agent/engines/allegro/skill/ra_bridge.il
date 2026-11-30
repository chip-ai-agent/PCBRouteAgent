;; ra_bridge.il — PCBRouteAgent bridge for Cadence Allegro PCB Editor.
;;
;; Serves the line protocol of route_agent/engines/allegro/protocol.py:
;;   request  (one line): a SKILL list   (<id> "<command>" <arg> ...)
;;   reply    (one line): a JSON object  {"id": <id>, "ok": true, "result": [...]}
;; Everything is in the design's own frame (user units, y up, net names, etch subclass names).
;;
;; Start (the Python transport writes this script itself), one of:
;;   skill load "ra_bridge.il"
;;   skill RAServe("/path/req.fifo" "/path/rsp.fifo")     ; two named pipes (POSIX)
;;   skill RAServeFiles("/path/spool")                    ; request / reply files (any platform)
;;
;; STATUS: experimental (docs/engines/allegro.md). The commands were checked by hand on OrCAD X 26.1.
;; Every command body runs under errset, so a wrong call shows up as {"ok": false, "error": ...}
;; for that one command instead of ending the session. Calls that may differ between releases are
;; marked VERIFY.

RA_PROTOCOL = 1
RA_handles = makeTable("ra_handles" nil)   ; also at load, so RACmd* can be typed by hand
RA_count = 0
RA_workdir = nil                           ; where router files go; set by the server loops
RA_spin = 200000                           ; RAServeFiles: polls without a pause after a request

procedure( RAInit()                        ; forget every handle
  RA_handles = makeTable("ra_handles" nil)
  RA_count = 0
  t)

;; ------------------------------------------------------------------ JSON output (streamed)
procedure( RAEmitString(s out)
  let( (c)
    fprintf(out "\"")
    for( i 1 strlen(s)
      c = substring(s i 1)
      cond(
        ( c == "\""  fprintf(out "\\\"") )
        ( c == "\\"  fprintf(out "\\\\") )
        ( c == "\n"  fprintf(out " ") )
        ( c == "\t"  fprintf(out " ") )
        ( t          fprintf(out "%s" c) )))
    fprintf(out "\"")))

procedure( RAEmit(x out)
  cond(
    ( x == nil     fprintf(out "[]") )
    ( x == t       fprintf(out "true") )
    ( stringp(x)   RAEmitString(x out) )
    ( symbolp(x)   RAEmitString(symbolToString(x) out) )
    ( fixp(x)      fprintf(out "%d" x) )
    ( floatp(x)    fprintf(out "%.6f" x) )
    ( listp(x)
      let( ((first t))
        fprintf(out "[")
        foreach( item x
          unless( first fprintf(out ",") )
          first = nil
          RAEmit(item out))
        fprintf(out "]")) )
    ( t            RAEmitString(sprintf(nil "%L" x) out) )))

;; ------------------------------------------------------------------ helpers
procedure( RAHandleNew(dbid)
  let( (h)
    RA_count = RA_count + 1
    h = sprintf(nil "h%d" RA_count)
    RA_handles[h] = dbid
    h))

procedure( RALayerName(layer)                 ; "ETCH/TOP" -> "TOP"
  let( (parts)
    parts = parseString(layer "/")
    if( cadr(parts) cadr(parts) layer )))

procedure( RAEtchLayers()                     ; etch subclasses, top to bottom
  axlGetParam("paramLayerGroup:ETCH")->groupMembers)

procedure( RANetName(obj)
  if( obj && obj->net && obj->net->name obj->net->name "" ))

procedure( RANear(p q tol)
  abs(xCoord(p) - xCoord(q)) <= tol && abs(yCoord(p) - yCoord(q)) <= tol)

procedure( RARefresh()
  ;; Allegro hands out cached lists: after an edit or a DRC update the design's nets / branches /
  ;; drcs are stale until the design dbid is refreshed (seen on 26.1). The
  ;; read commands refresh first; the order "update, refresh, enumerate" was confirmed by hand for DRC.
  errset(axlDBRefreshId(axlDBGetDesign()))
  t)

procedure( RALayerSpan(se)                    ; ("ETCH/INNER1" "ETCH/INNER2") -> the etch layers between
  let( ((a RALayerName(car(se))) (b RALayerName(cadr(se))) (inside nil) (done nil) span)
    foreach( name RAEtchLayers()
      unless( done
        when( name == a || name == b
          if( inside || a == b then done = t else inside = t )
          span = cons(name span) )
        when( inside && !done && name != a && name != b span = cons(name span) )))
    if( span reverse(span) RAEtchLayers() )))

procedure( RADesignName()                     ; design->name is nil on 26.1
  let( (n)
    n = car(errset(axlCurrentDesign()))
    if( stringp(n) n "" )))

procedure( RAOutlineBox()
  ;; The box of the board outline shape when there is one; the design extents
  ;; (which are larger than the board) otherwise.
  let( (shapes bb)
    foreach( layer list("BOARD GEOMETRY/DESIGN_OUTLINE" "BOARD GEOMETRY/OUTLINE")
      unless( bb
        shapes = when( isCallable('axlDBGetShapes) car(errset(axlDBGetShapes(layer))) )
        when( shapes && listp(shapes) && car(shapes)->bBox bb = car(shapes)->bBox )))
    if( bb bb axlDBGetDesign()->bBox )))

procedure( RAPickBox(kinds x1 y1 x2 y2 pad)   ; objects of the find-filter kinds inside a window
  ;; Used where walking net->branches found nothing: copper that touches no net's copper has no
  ;; net at all in Allegro (26.1: segment, path and branch all report net nil). Only visible layers are selectable.
  let( (objs)
    car(errset( progn(
      axlClearSelSet()
      axlSetFindFilter(?enabled kinds ?onButtons kinds)
      axlAddSelectBox(list( (min(x1 x2) - pad):(min(y1 y2) - pad) (max(x1 x2) + pad):(max(y1 y2) + pad) ))
      objs = axlGetSelSet()
      axlClearSelSet() )))
    objs))

procedure( RAObjNet(obj)                      ; a segment has no net of its own; its cline has
  cond( ( RANetName(obj) != "" RANetName(obj) )
        ( obj && obj->parent RANetName(obj->parent) )
        ( t "" )))

procedure( RAObjLayer(obj)
  let( ((l if(obj->layer obj->layer when(obj->parent obj->parent->layer))))
    if( l RALayerName(l) "" )))

;; ------------------------------------------------------------------ read commands
procedure( RACmdHello()
  let( (u bb)
    u = axlDBGetDesignUnits()                 ; (t_units x_accuracy ...)
    bb = RAOutlineBox()
    list( RA_PROTOCOL sprintf(nil "%L" axlVersion('version)) RADesignName() car(u) cadr(u)
          list(xCoord(car(bb)) yCoord(car(bb)) xCoord(cadr(bb)) yCoord(cadr(bb))))))

procedure( RACmdLayers()
  RAEtchLayers())

procedure( RACmdNets()
  mapcar(lambda((n) n->name) axlDBGetDesign()->nets))

procedure( RACmdPins()
  let( (rows bb net kind layers se)
    foreach( sym axlDBGetDesign()->symbols
      foreach( pin sym->pins
        bb = pin->bBox
        net = RANetName(pin)
        se = pin->startEnd                    ; ("ETCH/TOP" "ETCH/BOTTOM") of the padstack
        cond(
          ( pin->isThrough
            kind = if( net == "" && !pin->number "npth" "thru" )
            ;; a through pin may span only part of the stack (seen on 26.1:
            ;; isThrough with startEnd INNER1..INNER2), so the span comes from startEnd
            layers = if( se RALayerSpan(se) RAEtchLayers() ) )
          ( t
            kind = "smd"
            layers = list( cond( (se RALayerName(car(se)))
                                 (pin->isMirrored car(last(RAEtchLayers())))
                                 (t car(RAEtchLayers())))) ))
        rows = cons( list( if(sym->refdes sym->refdes sym->name) if(pin->number pin->number "")
                           xCoord(pin->xy) yCoord(pin->xy) net
                           xCoord(cadr(bb)) - xCoord(car(bb)) yCoord(cadr(bb)) - yCoord(car(bb))
                           kind layers)
                     rows)))
    rows))

procedure( RACmdClines()
  let( (rows se)
    RARefresh()
    foreach( net axlDBGetDesign()->nets
      foreach( branch net->branches
        foreach( child branch->children
          when( child->objType == "path"
            foreach( seg child->segments     ; arcs are reported by their chord
              se = seg->startEnd
              rows = cons( list( RAHandleNew(seg) net->name RALayerName(child->layer)
                                 xCoord(car(se)) yCoord(car(se)) xCoord(cadr(se)) yCoord(cadr(se))
                                 seg->width)
                           rows))))))
    rows))

procedure( RACmdVias()
  let( (rows bb se layers)
    layers = RAEtchLayers()
    RARefresh()
    foreach( net axlDBGetDesign()->nets
      foreach( branch net->branches
        foreach( child branch->children
          when( child->objType == "via"
            bb = child->bBox
            se = child->startEnd              ; VERIFY: start / end etch layers of the via
            rows = cons( list( RAHandleNew(child) net->name xCoord(child->xy) yCoord(child->xy)
                               child->name     ; padstack name
                               xCoord(cadr(bb)) - xCoord(car(bb)) 0.0
                               if(se RALayerName(car(se)) car(layers))
                               if(se RALayerName(cadr(se)) car(last(layers))))
                         rows)))))
    rows))

procedure( RATryCns(fns layer names)           ; first number any (function, constraint name) gives; else 0
  let( (v)
    foreach( fn fns
      when( !numberp(v) && isCallable(fn)
        foreach( name names
          unless( numberp(v)
            v = car(errset(funcall(fn "DEFAULT" layer name)))
            when( listp(v) && numberp(car(v)) v = car(v) )))))
    if( numberp(v) v 0 )))

procedure( RACmdRules()
  ;; A failed read is reported as 0 / no padstacks and the driver falls back to its options
  ;; (track_width_mm, clearance_mm, via_padstack). axlCnsGetViaList works on 26.1.
  ;; On 26.1: axlCNSGetPhysical("DEFAULT" layer 'width_min) and axlCNSGetSpacing(... 'line_line).
  ;; The other spellings are tried for other releases.
  let( (w s vias top)
    top = strcat("ETCH/" car(RAEtchLayers()))
    w = RATryCns('(axlCNSGetPhysical axlCnsGetPhysical) top '(width_min min_line_width))
    s = RATryCns('(axlCNSGetSpacing axlCnsGetSpacing) top '(line_line line_to_line))
    vias = car(errset(axlCnsGetViaList("DEFAULT")))
    list( w s mapcar(lambda((v) list(v 0 0)) if(listp(vias) vias nil)))))

procedure( RACmdOutline()
  let( ((bb RAOutlineBox()) x1 y1 x2 y2)
    x1 = xCoord(car(bb))  y1 = yCoord(car(bb))  x2 = xCoord(cadr(bb))  y2 = yCoord(cadr(bb))
    list( list(x1 y1 x2 y1) list(x2 y1 x2 y2) list(x2 y2 x1 y2) list(x1 y2 x1 y1))))

;; ------------------------------------------------------------------ edit commands
procedure( RACmdAddCline(net layer width x1 y1 x2 y2)
  let( (path res)
    path = axlPathStart(list(x1:y1 x2:y2) width)
    res = axlDBCreatePath(path strcat("ETCH/" layer) net)    ; VERIFY: (r_path t_layer t_netName)
    unless( res error("axlDBCreatePath refused the segment") )
    ;; (l_dbids t_drcCreated). The handle is the new SEGMENT, like the handles "clines" hands out,
    ;; so deleting it never takes a neighbouring segment of the same cline with it.
    ;; Allegro may merge the new segment into copper that is already there (seen on 26.1 when the
    ;; same segment was added twice): the dbid is then dead, the handle resolves to nothing and
    ;; "delete" reports it missing, which sends the driver to delete_seg.
    let( ((path car(car(res))) seg)
      seg = when( path && path->objType if( path->segments car(path->segments) path ) )
      list( RAHandleNew(seg) if(cadr(res) 1 0) ))))

procedure( RACmdAddVia(net padstack x y)
  let( (res)
    res = axlDBCreateVia(padstack x:y net)                   ; VERIFY: (t_padstack l_point t_netName)
    unless( res error("axlDBCreateVia refused the via") )
    list( RAHandleNew(car(res)) if(cadr(res) 1 0) )))

procedure( RACmdDelete(@rest handles)
  let( (missing dbid)
    foreach( h handles
      dbid = RA_handles[h]
      if( dbid && dbid->objType && car(errset(axlDeleteObject(dbid)))
        then remove(h RA_handles)
        else missing = cons(h missing) ))
    missing))

procedure( RANetDbid(net)
  let( ((netId axlDBFindByName('net net)))     ; a dbid on 26.1
    when( netId && listp(netId) && !netId->objType netId = car(netId) )
    when( netId errset(axlDBRefreshId(netId)) )   ; its branches are cached too
    netId))

procedure( RASegAt(seg x1 y1 x2 y2 tol)
  let( ((se seg->startEnd))
    se && ( (RANear(car(se) x1:y1 tol) && RANear(cadr(se) x2:y2 tol)) ||
            (RANear(car(se) x2:y2 tol) && RANear(cadr(se) x1:y1 tol)) )))

procedure( RACmdDeleteSeg(net layer x1 y1 x2 y2)
  let( (netId (count 0) (tol 0.01))
    netId = RANetDbid(net)
    when( netId
      foreach( branch netId->branches
        foreach( child branch->children
          when( child->objType == "path" && RALayerName(child->layer) == layer
            foreach( seg child->segments
              when( RASegAt(seg x1 y1 x2 y2 tol)
                when( car(errset(axlDeleteObject(seg))) count = count + 1 )))))))
    ;; A trace that touches no copper of the net has no net (see RAPickBox), so the branch walk
    ;; cannot find it. Fallback: look in a window around the segment and accept an item
    ;; with the right layer and both end points whose net is the asked one or none.
    when( count == 0
      foreach( seg RAPickBox('(noall clinesegs) x1 y1 x2 y2 tol)
        when( member(RAObjNet(seg) list(net "")) && RAObjLayer(seg) == layer && RASegAt(seg x1 y1 x2 y2 tol)
          when( car(errset(axlDeleteObject(seg))) count = count + 1 ))))
    list(count)))

procedure( RACmdDeleteVia(net x y)
  let( (netId (count 0) (tol 0.01))
    netId = RANetDbid(net)
    when( netId
      foreach( branch netId->branches
        foreach( child branch->children
          when( child->objType == "via" && RANear(child->xy x:y tol)
            when( car(errset(axlDeleteObject(child))) count = count + 1 )))))
    when( count == 0                           ; fallback, as in RACmdDeleteSeg
      foreach( via RAPickBox('(noall vias) x y x y tol)
        when( via->objType == "via" && member(RAObjNet(via) list(net "")) && RANear(via->xy x:y tol)
          when( car(errset(axlDeleteObject(via))) count = count + 1 ))))
    list(count)))

procedure( RACmdDrc()
  ;; The order was confirmed by hand on 26.1: update, refresh the
  ;; design dbid, then enumerate. Without the refresh the list was empty or held dead markers
  ;; (every attribute nil). A marker names the OTHER party: copper without a net lists no name.
  let( (rows nets xy)
    errset(axlDRCUpdate(t))
    RARefresh()
    foreach( d axlDBGetDesign()->drcs
      nets = nil
      foreach( o d->violations
        when( RAObjNet(o) != "" nets = cons(RAObjNet(o) nets) ))
      xy = d->xy
      rows = cons( list( if(d->name d->name "DRC") if(xy xCoord(xy) 0.0) if(xy yCoord(xy) 0.0)
                         if(d->layer RALayerName(d->layer) "") nets
                         cond( (stringp(d->actual) d->actual)
                               (d->actual sprintf(nil "%L" d->actual))
                               (t "")))
                   rows))
    rows))

procedure( RACmdSave(path)
  unless( axlSaveDesign(?design path) error("axlSaveDesign failed") )
  list(path))

;; ------------------------------------------------------------------ server loop
procedure( RADispatch(cmd args)
  cond(
    ( cmd == "hello"      RACmdHello() )
    ( cmd == "layers"     RACmdLayers() )
    ( cmd == "nets"       RACmdNets() )
    ( cmd == "pins"       RACmdPins() )
    ( cmd == "clines"     RACmdClines() )
    ( cmd == "vias"       RACmdVias() )
    ( cmd == "rules"      RACmdRules() )
    ( cmd == "outline"    RACmdOutline() )
    ( cmd == "add_cline"  apply('RACmdAddCline args) )
    ( cmd == "add_via"    apply('RACmdAddVia args) )
    ( cmd == "delete"     apply('RACmdDelete args) )
    ( cmd == "delete_seg" apply('RACmdDeleteSeg args) )
    ( cmd == "delete_via" apply('RACmdDeleteVia args) )
    ( cmd == "drc"        RACmdDrc() )
    ( cmd == "save"       apply('RACmdSave args) )
    ( cmd == "router_probe" RACmdRouterProbe() )
    ( cmd == "router_run"   apply('RACmdRouterRun args) )
    ( t                   error("unknown command %s" cmd) )))

procedure( RAAnswer(req out)                  ; one request (as lineread gives it) -> one reply line
  ;; returns nil when the request was "quit", t otherwise
  let( (id cmd res (more t))
    if( listp(req) && req && listp(car(req)) && cadr(car(req))
      then
        req = car(req)
        id = car(req)
        cmd = cadr(req)
        if( cmd == "quit"
          then more = nil
               res = list(nil)
          else res = errset(RADispatch(cmd cddr(req))) )
        if( res
          then fprintf(out "{\"id\": %d, \"ok\": true, \"result\": " id)
               RAEmit(car(res) out)
               fprintf(out "}\n")
          else fprintf(out "{\"id\": %d, \"ok\": false, \"error\": " id)
               RAEmitString(sprintf(nil "%s: %L" cmd errset.errset) out)
               fprintf(out "}\n") )
      else fprintf(out "{\"id\": 0, \"ok\": false, \"error\": \"unreadable request\"}\n") )
    more))

procedure( RAServe(reqPath rspPath)
  let( (in out req (running t))
    RAInit()
    in = infile(reqPath)                      ; blocks until the Python side opens the pipe
    out = outfile(rspPath)
    unless( in && out error("RAServe: cannot open %s / %s" reqPath rspPath) )
    while( running && (req = lineread(in))
      when( listp(req) && listp(car(req))
        running = RAAnswer(req out)
        drain(out)))
    close(in)
    close(out)
    t))

procedure( RAPause()                          ; VERIFY: a one-second pause while idle
  cond( ( isCallable('axlSleep) errset(axlSleep(1)) )
        ( isCallable('sleep)    errset(sleep(1)) )
        ( t nil )))

procedure( RAServeFiles(dir)
  ;; The same conversation through files, for platforms without named pipes (Windows). Request k
  ;; is <dir>/req_k.txt, put there complete by the Python side; the reply is <dir>/rsp_k.txt, and
  ;; <dir>/rsp_k.ok is written after it is closed, so a reply is never read half-written.
  ;; <dir>/ready says the loop runs; a file <dir>/stop ends it. Allegro does not react to the
  ;; mouse while the loop runs.
  let( ((k 1) (running t) (idle 0) reqFile in req out mark)
    RAInit()
    RA_workdir = dir
    mark = outfile(strcat(dir "/ready"))
    unless( mark error("RAServeFiles: cannot write in %s" dir) )
    fprintf(mark "%d\n" RA_PROTOCOL)
    close(mark)
    while( running
      reqFile = sprintf(nil "%s/req_%d.txt" dir k)
      cond(
        ( isFile(reqFile)
          idle = 0
          in = infile(reqFile)
          req = lineread(in)
          close(in)
          out = outfile(sprintf(nil "%s/rsp_%d.txt" dir k))
          running = RAAnswer(req out)
          close(out)
          mark = outfile(sprintf(nil "%s/rsp_%d.ok" dir k))
          close(mark)
          k = k + 1 )
        ( isFile(strcat(dir "/stop")) running = nil )
        ( t
          idle = idle + 1
          when( idle > RA_spin RAPause() ) )))
    t))

;; ------------------------------------------------------------------ autorouter (Allegro PCB Router)
;; On Windows router_run runs
;; the router without a time limit (there is no `timeout` command).
;; VERIFY, all of this section: the router executable's name and location, the batch export /
;; import commands and the router's command-line options differ between releases. The flow is
;; fixed by the protocol: export the design -> run the router in batch on a do file -> import
;; the routed result. router_run answers (exit_code log_path message); exit_code -1 means the
;; router could not run at all (not installed, no license seat).

procedure( RARouterExe()
  ;; $ROUTEAGENT_ALLEGRO_ROUTER, else the places it was seen in: tools/bin (Linux) and
  ;; tools/bin/32bit/specctra.exe (Windows, OrCAD X 26.1).
  let( (root exe found)
    root = getShellEnvVar("CDSROOT")
    exe = getShellEnvVar("ROUTEAGENT_ALLEGRO_ROUTER")
    if( exe && isFile(exe)
      then exe
      else
        when( root
          foreach( rel list("/tools/bin/specctra" "/tools/bin/specctra.exe"
                            "/tools/bin/32bit/specctra.exe" "/tools/pcb/bin/specctra")
            when( !found && isFile(strcat(root rel)) found = strcat(root rel) )))
        found )))

procedure( RAWindows()
  getShellEnvVar("OS") == "Windows_NT")

procedure( RARouterDir()                      ; the server's directory, else a temp directory
  let( (d)
    foreach( c list(RA_workdir getShellEnvVar("ROUTEAGENT_WORKDIR") getShellEnvVar("TEMP")
                    getShellEnvVar("TMP") "/tmp")
      when( !d && c d = c ))
    d))

procedure( RACmdRouterProbe()
  let( ((exe RARouterExe()))
    list( if(exe 1 0) if(exe exe "PCB Router executable not found") )))

procedure( RACmdRouterRun(lines timeoutS)
  let( ((exe RARouterExe()) dir tag dsn doFile ses log out status)
    if( !exe
      then list(-1 "" "PCB Router executable not found")
      else
        ;; files of this call only: a per-call name, and nothing left from an earlier run is read
        RA_routerRuns = if( boundp('RA_routerRuns) RA_routerRuns + 1 1 )
        dir = RARouterDir()
        tag = sprintf(nil "%s/ra_router_%d_%d" dir
                      if(isCallable('ipcGetPid) ipcGetPid() 0) RA_routerRuns)
        dsn = strcat(tag ".dsn")
        doFile = strcat(tag ".do")
        ses = strcat(tag ".ses")
        log = strcat(tag ".log")
        when( isFile(ses) deleteFile(ses) )
        out = outfile(doFile)
        foreach( line lines fprintf(out "%s\n" line) )
        fprintf(out "write session %s\nquit\n" ses)
        close(out)
        axlShell(sprintf(nil "specctra_out %s" dsn))                       ; VERIFY: batch export
        status = system( if( RAWindows()
                           ;; no `timeout` command there: the router runs until it ends
                           sprintf(nil "\"%s\" %s -do %s -quit -nog > %s 2>&1" exe dsn doFile log)
                           sprintf(nil "timeout %d %s %s -do %s -quit -nog > %s 2>&1"
                                   fix(timeoutS) exe dsn doFile log) ))   ; VERIFY: options, exit status
        cond(
          ( status == 124 list(124 log "the router timed out") )
          ( !isFile(ses)  list(-1 log "the router wrote no session file (license?)") )
          ( numberp(status) && status != 0 list(status log "the router reported a failure") )
          ( t
            axlShell(sprintf(nil "specctra_in %s" ses))                    ; VERIFY: batch import
            RA_handles = makeTable("ra_handles" nil)                       ; every dbid is new now
            list(0 log "") )))))
