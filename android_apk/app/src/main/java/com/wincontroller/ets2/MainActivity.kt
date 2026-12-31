package com.wincontroller.ets2

import android.Manifest
import android.annotation.SuppressLint
import android.app.AlertDialog
import android.bluetooth.BluetoothAdapter
import android.bluetooth.BluetoothDevice
import android.bluetooth.BluetoothManager
import android.bluetooth.BluetoothSocket
import android.content.pm.PackageManager
import android.hardware.Sensor
import android.hardware.SensorEvent
import android.hardware.SensorEventListener
import android.hardware.SensorManager
import android.os.Build
import android.os.Bundle
import android.view.MotionEvent
import android.view.View
import android.widget.Button
import android.widget.EditText
import android.widget.LinearLayout
import android.widget.TextView
import android.widget.Toast
import androidx.appcompat.app.AppCompatActivity
import androidx.core.app.ActivityCompat
import androidx.core.content.ContextCompat
import org.json.JSONObject
import java.io.OutputStream
import java.net.DatagramPacket
import java.net.DatagramSocket
import java.net.InetAddress
import java.util.UUID
import java.util.concurrent.Executors
import kotlin.math.abs

class MainActivity : AppCompatActivity(), SensorEventListener {

    private val executor = Executors.newSingleThreadExecutor()
    private val sppUuid: UUID = UUID.fromString("00001101-0000-1000-8000-00805F9B34FB")

    private var useBluetooth = false
    private var tiltEnabled = false
    private var pcIp = "192.168.1.15"
    private var pcPin = ""

    private var udpSocket: DatagramSocket? = null
    private var btSocket: BluetoothSocket? = null
    private var btOut: OutputStream? = null

    private lateinit var sensorManager: SensorManager
    private lateinit var steerSlider: SteeringSliderView
    private lateinit var tvStatus: TextView
    private lateinit var btnTilt: Button
    private var lastTiltSent = 0f

    @SuppressLint("ClickableViewAccessibility")
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        setContentView(R.layout.activity_main)

        tvStatus = findViewById(R.id.tvStatus)
        btnTilt = findViewById(R.id.btnTilt)
        steerSlider = findViewById(R.id.steerSlider)
        sensorManager = getSystemService(SENSOR_SERVICE) as SensorManager

        val prefs = getSharedPreferences("ets2_pad", MODE_PRIVATE)
        pcIp = prefs.getString("ip", "192.168.1.15") ?: "192.168.1.15"
        pcPin = prefs.getString("pin", "") ?: ""
        udpSocket = DatagramSocket()

        findViewById<Button>(R.id.btnSetup).setOnClickListener { showConnectDialog() }
        btnTilt.setOnClickListener {
            tiltEnabled = !tiltEnabled
            btnTilt.text = if (tiltEnabled) "Tilt: ON" else "Tilt: OFF"
            if (!tiltEnabled) {
                steerSlider.setExternalSteer(0f)
                sendPacket(JSONObject().put("cmd", "steer").put("value", 0.0))
            }
        }

        steerSlider.onSteer = { value ->
            sendPacket(JSONObject().put("cmd", "steer").put("value", value.toDouble()))
        }

        // Hold pedals & horn/retarder
        bindHold(R.id.btnGas, "gas")
        bindHold(R.id.btnBrake, "brake")
        bindHold(R.id.btnHorn, "horn")
        bindHold(R.id.btnAirHorn, "airhorn")
        bindHold(R.id.btnRetarder, "eng_brake")

        // Tap cab dashboard switches
        bindTap(R.id.btnEngine, "engine")
        bindTap(R.id.btnHandbrake, "handbrake")
        bindTap(R.id.btnCruise, "cruise")
        bindTap(R.id.btnBlinkL, "blinker_left")
        bindTap(R.id.btnBlinkR, "blinker_right")
        bindTap(R.id.btnHazard, "hazards")
        bindTap(R.id.btnLights, "lights")
        bindTap(R.id.btnHiBeam, "highbeam")
        bindTap(R.id.btnWipers, "wipers")
        bindTap(R.id.btnTrailer, "trailer")
        bindTap(R.id.btnCam1, "cam_cabin")
        bindTap(R.id.btnCam2, "cam_chase")
        bindTap(R.id.btnGearUp, "shift_up")
        bindTap(R.id.btnGearDown, "shift_down")
        bindTap(R.id.btnPause, "pause")
    }

    override fun onResume() {
        super.onResume()
        val accel = sensorManager.getDefaultSensor(Sensor.TYPE_ACCELEROMETER)
        if (accel != null) {
            sensorManager.registerListener(this, accel, SensorManager.SENSOR_DELAY_GAME)
        }
    }

    override fun onPause() {
        super.onPause()
        sensorManager.unregisterListener(this)
    }

    override fun onSensorChanged(event: SensorEvent) {
        if (!tiltEnabled || steerSlider.isTouched) return
        // Landscape tilt along Y axis (~ -5.5 .. +5.5 m/s^2)
        val norm = (event.values[1] / 5.5f).coerceIn(-1f, 1f)
        if (abs(norm - lastTiltSent) > 0.04f) {
            lastTiltSent = norm
            steerSlider.setExternalSteer(norm)
            sendPacket(JSONObject().put("cmd", "steer").put("value", norm.toDouble()))
        }
    }

    override fun onAccuracyChanged(sensor: Sensor?, accuracy: Int) {}

    private fun bindTap(id: Int, name: String) {
        findViewById<View>(id).setOnClickListener {
            sendPacket(JSONObject().put("cmd", "tap").put("name", name))
        }
    }

    @SuppressLint("ClickableViewAccessibility")
    private fun bindHold(id: Int, name: String) {
        findViewById<View>(id).setOnTouchListener { v, event ->
            when (event.actionMasked) {
                MotionEvent.ACTION_DOWN -> {
                    v.isPressed = true
                    sendPacket(JSONObject().put("cmd", "btn").put("name", name).put("down", true))
                }
                MotionEvent.ACTION_UP, MotionEvent.ACTION_CANCEL -> {
                    v.isPressed = false
                    sendPacket(JSONObject().put("cmd", "btn").put("name", name).put("down", false))
                }
            }
            true
        }
    }

    private fun showConnectDialog() {
        val options = arrayOf("Wi-Fi Low-Latency (UDP)", "Bluetooth (Paired Windows PC)")
        AlertDialog.Builder(this)
            .setTitle("ETS2 Connection")
            .setItems(options) { _, which ->
                if (which == 0) showWifiDialog() else pickBluetoothDevice()
            }
            .show()
    }

    private fun showWifiDialog() {
        val box = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(40, 20, 40, 10)
        }
        val ipInput = EditText(this).apply { hint = "Windows PC IP"; setText(pcIp) }
        val pinInput = EditText(this).apply { hint = "4-digit PC PIN"; setText(pcPin) }
        box.addView(ipInput)
        box.addView(pinInput)

        AlertDialog.Builder(this)
            .setTitle("Wi-Fi UDP Settings")
            .setView(box)
            .setPositiveButton("Connect") { _, _ ->
                pcIp = ipInput.text.toString().trim()
                pcPin = pinInput.text.toString().trim()
                getSharedPreferences("ets2_pad", MODE_PRIVATE).edit()
                    .putString("ip", pcIp)
                    .putString("pin", pcPin)
                    .apply()
                useBluetooth = false
                tvStatus.text = "Wi-Fi: $pcIp"
            }
            .setNegativeButton("Cancel", null)
            .show()
    }

    private fun hasBtPermission(): Boolean {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.S) {
            return ContextCompat.checkSelfPermission(this, Manifest.permission.BLUETOOTH_CONNECT) ==
                PackageManager.PERMISSION_GRANTED
        }
        return true
    }

    @SuppressLint("MissingPermission")
    private fun pickBluetoothDevice() {
        if (!hasBtPermission()) {
            ActivityCompat.requestPermissions(
                this,
                arrayOf(Manifest.permission.BLUETOOTH_CONNECT, Manifest.permission.BLUETOOTH_SCAN),
                301
            )
            return
        }
        val manager = getSystemService(BLUETOOTH_SERVICE) as BluetoothManager
        val adapter: BluetoothAdapter? = manager.adapter
        if (adapter == null || !adapter.isEnabled) {
            Toast.makeText(this, "Turn ON Bluetooth first", Toast.LENGTH_SHORT).show()
            return
        }
        val paired = adapter.bondedDevices.toList()
        if (paired.isEmpty()) {
            Toast.makeText(this, "Pair your Windows PC in Bluetooth settings first", Toast.LENGTH_LONG).show()
            return
        }
        val labels = paired.map { "${it.name ?: "PC"} (${it.address})" }.toTypedArray()
        AlertDialog.Builder(this)
            .setTitle("Select Windows PC")
            .setItems(labels) { _, which -> connectBluetooth(paired[which]) }
            .show()
    }

    @SuppressLint("MissingPermission")
    private fun connectBluetooth(device: BluetoothDevice) {
        tvStatus.text = "BT Connecting..."
        executor.execute {
            try {
                btSocket?.close()
                val sock: BluetoothSocket = try {
                    val m = device.javaClass.getMethod("createRfcommSocket", Int::class.javaPrimitiveType)
                    m.invoke(device, 4) as BluetoothSocket
                } catch (_: Exception) {
                    device.createRfcommSocketToServiceRecord(sppUuid)
                }
                sock.connect()
                btSocket = sock
                btOut = sock.outputStream
                useBluetooth = true
                runOnUiThread { tvStatus.text = "BT Connected" }
            } catch (e: Exception) {
                runOnUiThread {
                    tvStatus.text = "BT Failed"
                    Toast.makeText(this, "Bluetooth failed: ${e.message}", Toast.LENGTH_LONG).show()
                }
            }
        }
    }

    private fun sendPacket(payload: JSONObject) {
        payload.put("pin", pcPin)
        executor.execute {
            if (useBluetooth) {
                try {
                    val out = btOut ?: return@execute
                    out.write((payload.toString() + "
").toByteArray(Charsets.UTF_8))
                    out.flush()
                } catch (_: Exception) {
                    runOnUiThread { tvStatus.text = "BT Lost" }
                }
            } else {
                try {
                    val bytes = payload.toString().toByteArray(Charsets.UTF_8)
                    val pkt = DatagramPacket(bytes, bytes.size, InetAddress.getByName(pcIp), 8766)
                    udpSocket?.send(pkt)
                } catch (_: Exception) {
                }
            }
        }
    }

    override fun onDestroy() {
        super.onDestroy()
        try { btSocket?.close() } catch (_: Exception) {}
        try { udpSocket?.close() } catch (_: Exception) {}
        executor.shutdownNow()
    }
}
