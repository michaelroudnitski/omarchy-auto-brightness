import QtQuick
import Quickshell.Io

Item {
  id: root
  visible: false

  // Injected by omarchy-shell's singleton service loader.
  property var shell: null
  property var manifest: null

  readonly property string pluginId: manifest ? String(manifest.id) : "hz.auto-brightness"
  property bool automatic: true
  property int offsetPercent: 0
  property int speed: 2
  property int smoothing: 5
  property bool manualOverride: false
  property real lux: 0
  property real brightness: 0
  property real targetBrightness: 0
  property int learnedCount: 0
  property string modelPath: ""
  property string pausedReason: ""
  readonly property var lockService: shell ? shell.serviceFor("omarchy.lock") : null
  readonly property var idleService: shell ? shell.serviceFor("omarchy.idle") : null
  readonly property bool sessionBlocked: !!((lockService && lockService.locked) ||
    (idleService && idleService.idledThisCycle))
  property bool statusReady: false
  property string error: ""
  property bool settingsReady: false

  function clamp(value, minimum, maximum, fallback) {
    var number = Math.round(Number(value))
    if (!isFinite(number)) number = fallback
    return Math.max(minimum, Math.min(maximum, number))
  }

  function currentSettings() {
    var config = shell ? shell.barConfig : null
    var layout = config && config.layout ? config.layout : null
    if (!layout) return ({})

    var sections = ["left", "center", "right"]
    for (var s = 0; s < sections.length; s++) {
      var entries = layout[sections[s]]
      if (!Array.isArray(entries)) continue
      for (var i = 0; i < entries.length; i++) {
        var entry = entries[i]
        var id = typeof entry === "object" && entry !== null ? entry.id : entry
        if (String(id || "") === pluginId)
          return typeof entry === "object" && entry !== null ? entry : ({})
      }
    }
    return ({})
  }

  function applySettings() {
    if (!shell) return
    var settings = currentSettings()
    var nextAutomatic = settings.automatic === undefined ? true : settings.automatic === true
    var nextOffset = clamp(settings.offset, -20, 20, 0)
    var nextSpeed = clamp(settings.speed, 1, 5, 2)
    var nextSmoothing = clamp(settings.smoothing, 1, 10, 5)
    var tuningChanged = settingsReady &&
      (nextOffset !== offsetPercent || nextSpeed !== speed || nextSmoothing !== smoothing)

    automatic = nextAutomatic
    offsetPercent = nextOffset
    speed = nextSpeed
    smoothing = nextSmoothing
    settingsReady = true

    if (!automatic || sessionBlocked) {
      restartTimer.stop()
      autoProcess.running = false
      manualOverride = false
      pausedReason = sessionBlocked ? "Session idle or locked" : ""
    } else if (tuningChanged || !autoProcess.running) {
      restart()
    }
  }

  function restart() {
    if (!automatic || !settingsReady || sessionBlocked) return
    statusReady = false
    manualOverride = false
    error = ""
    if (autoProcess.running) autoProcess.running = false
    restartTimer.restart()
  }

  function resetLearning() {
    if (autoProcess.running) autoProcess.write("reset\n")
  }

  function applyState(raw) {
    try {
      var state = JSON.parse(String(raw || "{}"))
      if (state.error) {
        statusReady = false
        error = String(state.error)
        return
      }
      lux = Number(state.lux || 0)
      brightness = Number(state.brightness || 0)
      targetBrightness = Number(state.target || 0)
      manualOverride = state.manualOverride === true
      learnedCount = Number(state.learnedCount || 0)
      modelPath = String(state.modelPath || "")
      pausedReason = String(state.pausedReason || "")
      statusReady = true
      error = ""
    } catch (parseError) {
      error = "Invalid automatic-brightness status"
    }
  }

  onShellChanged: if (shell) Qt.callLater(applySettings)
  onSessionBlockedChanged: if (settingsReady) applySettings()

  Connections {
    target: root.shell
    function onBarConfigChanged() { root.applySettings() }
  }

  Timer {
    id: restartTimer
    interval: 1000
    repeat: false
    onTriggered: {
      if (!root.automatic || !root.settingsReady || root.sessionBlocked) return
      autoProcess.command = [
        Qt.resolvedUrl("bin/auto-brightness").toString().replace(/^file:\/\//, ""),
        String(root.offsetPercent),
        String(root.speed),
        String(root.smoothing)
      ]
      autoProcess.running = true
    }
  }

  Process {
    id: autoProcess
    stdinEnabled: true
    stdout: SplitParser { onRead: function(line) { root.applyState(line) } }
    stderr: SplitParser {
      onRead: function(line) {
        var message = String(line || "").trim()
        if (message) root.error = message
      }
    }
    onRunningChanged: {
      if (!running && root.automatic && root.settingsReady && !root.sessionBlocked && !restartTimer.running)
        restartTimer.restart()
    }
  }

  IpcHandler {
    target: "hz.auto-brightness-backend"

    function status(): string {
      return JSON.stringify({
        enabled: root.automatic,
        lux: root.lux,
        brightness: root.brightness,
        target: root.targetBrightness,
        manualOverride: root.manualOverride,
        learnedCount: root.learnedCount,
        modelPath: root.modelPath,
        pausedReason: root.pausedReason,
        offset: root.offsetPercent,
        speed: root.speed,
        smoothing: root.smoothing,
        ready: root.statusReady,
        error: root.error
      })
    }

    function resume(): void { root.restart() }
    function resetLearning(): void { root.resetLearning() }
  }
}
