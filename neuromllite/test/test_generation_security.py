import os
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from neuromllite import Cell, InputSource, Network, NetworkReader, Population, Simulation
from neuromllite.NetworkGenerator import (
    _extract_pynn_components_to_neuroml,
    generate_and_run,
    generate_network,
    generate_neuroml2_from_network,
)
from neuromllite.PyNNHandler import PyNNHandler


class TestGenerationSecurity(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.marker = os.path.join(self.temp.name, "marker")
        self.payload = '__import__("pathlib").Path(%r).touch()' % self.marker

    def test_cell_and_input_parameter_names_are_not_executable(self):
        for kind in ("cell", "input"):
            with self.subTest(kind=kind):
                net = Network(id="net")
                key = 'thresh = "0"; %s #' % self.payload
                if kind == "cell":
                    net.cells.append(
                        Cell(id="cell", neuroml2_cell="iafCell", parameters={key: 0})
                    )
                    net.populations.append(
                        Population(id="pop", size=1, component="cell")
                    )
                else:
                    net.input_sources.append(
                        InputSource(
                            id="input", neuroml2_input="pulseGenerator", parameters={key: 0}
                        )
                    )
                with self.assertRaisesRegex(ValueError, "parameter name"):
                    generate_neuroml2_from_network(net, target_dir=self.temp.name)
                self.assertFalse(os.path.exists(self.marker))

    def test_valid_parameters_preserve_string_values(self):
        net = Network(id="net", parameters={"threshold": -50})
        net.cells.append(
            Cell(id="cell", neuroml2_cell="iafCell", parameters={"thresh": "threshold"})
        )
        net.input_sources.append(
            InputSource(
                id="stim",
                neuroml2_input="pulseGenerator",
                parameters={"delay": "10ms", "duration": "20ms", "amplitude": "1nA"},
            )
        )
        filename, doc = generate_neuroml2_from_network(net, target_dir=self.temp.name)
        self.assertEqual(doc.iaf_cells[0].thresh, "-50")
        self.assertEqual(doc.pulse_generators[0].delay, "10ms")
        self.assertTrue(os.path.isfile(filename))

    def test_reader_allowlist(self):
        for name in ("BBPConnectomeReader", "PsyNeuLinkReader", "SonataReader"):
            with self.subTest(name=name):
                reader = MagicMock()
                reader.get_locations.return_value = {}
                module = SimpleNamespace(**{name: lambda: reader})
                net = Network(id="net", network_reader=NetworkReader(type=name, parameters={}))
                with patch("neuromllite.NetworkGenerator.import_module", return_value=module) as imp:
                    generate_network(net, MagicMock())
                imp.assert_called_once_with("neuromllite." + name)
                reader.parse.assert_called_once()

        net = Network(id="net", network_reader=NetworkReader(type=self.payload))
        with patch("neuromllite.NetworkGenerator.import_module") as imp:
            with self.assertRaisesRegex(ValueError, "Unsupported network reader"):
                generate_network(net, MagicMock())
            imp.assert_not_called()
        self.assertFalse(os.path.exists(self.marker))

    def test_pynn_component_types_are_not_executable(self):
        import sys

        fake_neuroml = SimpleNamespace()
        fake_pynn = SimpleNamespace(neuroml=fake_neuroml)
        for kind in ("cell", "input"):
            net = Network(id="net")
            if kind == "cell":
                net.cells.append(Cell(id="cell", pynn_cell=self.payload))
            else:
                net.input_sources.append(InputSource(id="stim", pynn_input=self.payload))
            with self.subTest(kind=kind), patch.dict(
                sys.modules, {"pyNN": fake_pynn, "pyNN.neuroml": fake_neuroml}
            ):
                with self.assertRaisesRegex(ValueError, "PyNN component name"):
                    _extract_pynn_components_to_neuroml(net)
        self.assertFalse(os.path.exists(self.marker))

    def test_pynn_cell_id_is_data(self):
        cell = SimpleNamespace(
            default_initial_values={},
            parameter_space={"v_rest": SimpleNamespace(base_value=-65)},
        )
        handler = MagicMock()
        handler.sim.IF_cond_alpha.return_value = cell
        handler.populations = {}
        cell_id = 'cell"]; %s #' % self.payload
        net = Network(id="net")
        net.cells.append(Cell(id=cell_id, pynn_cell="IF_cond_alpha", parameters={}))
        sim = Simulation(id="sim", duration=1, dt=0.1)
        with patch("neuromllite.PyNNHandler.PyNNHandler", return_value=handler), patch(
            "neuromllite.NetworkGenerator.generate_network"
        ):
            generate_and_run(sim, simulator="PyNN_neuroml", network=net)
        handler.set_cells.assert_called_once_with({cell_id: cell})
        self.assertEqual(cell.default_initial_values["v"], -65)
        self.assertFalse(os.path.exists(self.marker))

    def test_pynn_simulator_rejects_executable_component_names(self):
        handler = MagicMock()
        handler.populations = {}
        net = Network(id="net")
        net.cells.append(Cell(id="cell", pynn_cell=self.payload))
        sim = Simulation(id="sim", duration=1, dt=0.1)
        with patch("neuromllite.PyNNHandler.PyNNHandler", return_value=handler):
            with self.assertRaisesRegex(ValueError, "PyNN component name"):
                generate_and_run(sim, simulator="PyNN_neuroml", network=net)
        handler.set_cells.assert_not_called()

        handler = PyNNHandler.__new__(PyNNHandler)
        handler.sim = MagicMock()
        handler.input_sources = {}
        with self.assertRaisesRegex(ValueError, "PyNN component name"):
            handler.add_input_source(
                InputSource(id="stim", pynn_input=self.payload), Network(id="net")
            )
        self.assertFalse(os.path.exists(self.marker))

    def test_pynn_handler_ids_are_data(self):
        handler = PyNNHandler.__new__(PyNNHandler)
        handler.populations = {}
        handler.projections = {}
        handler.input_sources = {}
        handler.input_info = {}
        handler.cells = {"cell": object()}
        handler.receptor_types = {"syn": "excitatory"}
        handler.sim = MagicMock()
        population = handler.sim.Population.return_value
        population.positions = [[0], [0], [0]]
        bad_id = 'id"]; %s #' % self.payload
        handler.handle_population(bad_id, "cell", 1)
        handler.handle_location(0, bad_id, "cell", 1, 2, 3)
        handler.handle_projection(bad_id, bad_id, bad_id, "syn")
        handler.handle_connection(bad_id, 0, bad_id, bad_id, "syn", 0, 0, weight=2, delay=3)
        handler.finalise_projection(bad_id, bad_id, bad_id, "syn")
        handler.add_input_source(InputSource(id=bad_id, pynn_input="DCSource"), Network(id="net"))
        handler.handle_input_list(bad_id, bad_id, bad_id, 1)
        handler.handle_single_input(bad_id, 0, 0)
        self.assertEqual(population.positions, [[1], [2], [3]])
        handler.sim.FromListConnector.assert_called_once_with(
            [(0, 0, 2.0, 3.0)], column_names=["weight", "delay"]
        )
        population.__getitem__.return_value.inject.assert_called_once_with(
            handler.input_sources[bad_id]
        )
        self.assertFalse(os.path.exists(self.marker))
