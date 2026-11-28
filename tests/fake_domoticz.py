"""Minimal stand-in for the Domoticz plugin API, enough to run plugin.py
outside Domoticz. install() puts it in sys.modules and creates the
Parameters/Settings/Devices/Images globals that Domoticz normally injects."""
import builtins
import sys
import types

LOG = []


class _Image:
    def __init__(self, filename):
        self.filename = filename

    def Create(self):
        pass


class _Device:
    def __init__(self, Name="", Unit=0, **kwargs):
        self.Name = Name
        self.Unit = Unit
        self.nValue = 0
        self.sValue = ""
        self.Image = kwargs.get("Image", 0)

    def Create(self):
        builtins.Devices[self.Unit] = self

    def Update(self, nValue=0, sValue="", Name=None, Image=None, **kwargs):
        self.nValue = nValue
        self.sValue = sValue
        if Name is not None:
            self.Name = Name
        if Image is not None:
            self.Image = Image


def install(parameters, settings=None):
    module = types.ModuleType("Domoticz")
    module.Log = lambda msg: LOG.append(("log", msg))
    module.Error = lambda msg: LOG.append(("error", msg))
    module.Debug = lambda msg: LOG.append(("debug", msg))
    module.Debugging = lambda level: None
    module.Heartbeat = lambda seconds: None
    module.Image = _Image
    module.Device = _Device
    sys.modules["Domoticz"] = module
    builtins.Parameters = parameters
    builtins.Settings = settings if settings is not None else {"Location": "52.37;4.90"}
    builtins.Devices = {}
    builtins.Images = {}
    LOG.clear()
    return module


def errors():
    return [msg for kind, msg in LOG if kind == "error"]
