package com.wincontroller.ets2

import android.content.Context
import android.graphics.Canvas
import android.graphics.Color
import android.graphics.Paint
import android.graphics.RectF
import android.util.AttributeSet
import android.view.MotionEvent
import android.view.View

class SteeringSliderView @JvmOverloads constructor(
    context: Context,
    attrs: AttributeSet? = null
) : View(context, attrs) {

    var onSteer: ((Float) -> Unit)? = null
    var isTouched = false
        private set

    private var normValue = 0f
    private val trackRect = RectF()

    private val bgPaint = Paint(Paint.ANTI_ALIAS_FLAG).apply {
        color = Color.parseColor("#151C28")
        style = Paint.Style.FILL
    }
    private val borderPaint = Paint(Paint.ANTI_ALIAS_FLAG).apply {
        color = Color.parseColor("#F59E0B")
        style = Paint.Style.STROKE
        strokeWidth = 4f
    }
    private val centerLinePaint = Paint(Paint.ANTI_ALIAS_FLAG).apply {
        color = Color.parseColor("#475569")
        strokeWidth = 4f
    }
    private val knobPaint = Paint(Paint.ANTI_ALIAS_FLAG).apply {
        color = Color.parseColor("#F59E0B")
        style = Paint.Style.FILL
    }

    fun setExternalSteer(value: Float) {
        if (!isTouched) {
            normValue = value.coerceIn(-1f, 1f)
            invalidate()
        }
    }

    override fun onDraw(canvas: Canvas) {
        super.onDraw(canvas)
        val pad = 10f
        trackRect.set(pad, pad, width - pad, height - pad)
        canvas.drawRoundRect(trackRect, 28f, 28f, bgPaint)
        canvas.drawRoundRect(trackRect, 28f, 28f, borderPaint)

        val cx = width / 2f
        val cy = height / 2f
        canvas.drawLine(cx, pad + 20f, cx, height - pad - 20f, centerLinePaint)

        val knobR = (height * 0.28f).coerceAtMost(56f)
        val maxOffset = (width / 2f) - knobR - 20f
        val kx = cx + (normValue * maxOffset)
        canvas.drawCircle(kx, cy, knobR, knobPaint)
    }

    override fun onTouchEvent(event: MotionEvent): Boolean {
        val cx = width / 2f
        val maxOffset = ((width / 2f) - 56f).coerceAtLeast(1f)
        when (event.actionMasked) {
            MotionEvent.ACTION_DOWN, MotionEvent.ACTION_MOVE -> {
                isTouched = true
                normValue = ((event.x - cx) / maxOffset).coerceIn(-1f, 1f)
                invalidate()
                onSteer?.invoke(normValue)
            }
            MotionEvent.ACTION_UP, MotionEvent.ACTION_CANCEL -> {
                isTouched = false
                normValue = 0f
                invalidate()
                onSteer?.invoke(0f)
            }
        }
        return true
    }
}
